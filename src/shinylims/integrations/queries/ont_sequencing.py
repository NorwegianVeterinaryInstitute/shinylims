"""
ONT sequencing queries: one row per Nanopore sequencing run, read directly from
Clarity Postgres.

Lineage: Nanopore Prep (libraries, `Experiment Name`) -> Nanopore Pooling (pool)
-> Nanopore Sequencing (run). Nanopore Prep & Seq v2.0 (live 2026-12-11) reuses
the v1.4 master steps under new protocol step names, so anchoring on the master
step reads both the old and the new setup. Run metrics (flow cell, kit, yield,
N50) are process fields on the sequencing step, filled by parse-ont-file.py and
required by check-ont-seq-fields.py in nvi_lims_epps.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from shinylims.integrations.clarity_models import (
    Artifact,
    ArtifactSampleMap,
    ProcessType,
    Project,
    Sample,
    SampleUdfView,
)
from shinylims.integrations.queries._shared import (
    _load_artifact_udfs,
    _load_operator_initials,
    _load_process_udfs,
)
from shinylims.integrations.queries.sequencing import (
    _all_input_artifacts_by_process,
    _coerce_float,
    _producer_by_artifact,
    get_sequencing_processes,
)

# Master step names (processtype.displayname), not protocol step names.
ONT_SEQUENCING_STEP_NAMES = ("Nanopore Sequencing (Nanopore Prep & Seq v1.4)",)

# Runs left off the page: 24-8680 is the dummy_flongle validation run from the LIMS setup.
ONT_SEQUENCING_RUNIDS_TO_EXCLUDE = frozenset({"24-8680"})

ONT_RUN_PROCESS_UDFS = {
    "Comment",
    "Estimated Data Yield (Gb)",
    "Estimated N50 (kb)",
    "Estimated N50 (kb) - OLD FIELD",
    "Flow cell ID",
    "Flow cell type",
    "Kit type",
    "Total Input Amount (ng)",
}
ONT_PREP_PROCESS_UDFS = {"Input amount to prep (ng)"}

ONT_SEQUENCING_COLUMNS = [
    "seq_limsid",
    "Seq Date",
    "Operator",
    "Experiment Name",
    "Pool",
    "Species",
    "Sample Count",
    "Flow Cell ID",
    "Flow Cell Type",
    "Kit Type",
    "Total Input (ng)",
    "Prep Input (ng)",
    "Data Yield (Gb)",
    "N50 (kb)",
    "Comment",
]


# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------

def _join_unique(values) -> str | None:
    items: list[str] = []
    for value in values:
        text = str(value).strip() if value is not None else ""
        if text and text not in items:
            items.append(text)
    return ", ".join(items) if items else None


def _n50_kb(run_udfs: dict[str, str]) -> float | None:
    """N50 in kb; the first runs stored it in a since-renamed field."""
    value = _coerce_float(run_udfs.get("Estimated N50 (kb)"))
    if value is None:
        value = _coerce_float(run_udfs.get("Estimated N50 (kb) - OLD FIELD"))
    return value


def _ont_sequencing_type_ids(session: Session) -> list[int]:
    rows = session.execute(
        select(ProcessType.typeid).where(ProcessType.displayname.in_(ONT_SEQUENCING_STEP_NAMES))
    ).all()
    return sorted(typeid for (typeid,) in rows)


def _load_artifact_names(session: Session, artifact_ids: list[int]) -> dict[int, str]:
    if not artifact_ids:
        return {}
    rows = session.execute(
        select(Artifact.artifactid, Artifact.name).where(Artifact.artifactid.in_(artifact_ids))
    ).all()
    return {artifactid: name for artifactid, name in rows if name}


def _load_artifact_samples(
    session: Session,
    artifact_ids: list[int],
) -> dict[int, list[tuple[int, str | None]]]:
    """Samples in each artifact as (sample processid, species or project name).

    Same labelling as the Illumina page: Species, or the project name when the
    species is missing or `Not Applicable`.
    """
    if not artifact_ids:
        return {}

    species_udf = SampleUdfView.__table__.alias("species_udf")
    rows = session.execute(
        select(
            ArtifactSampleMap.artifactid,
            Sample.processid,
            Project.name,
            species_udf.c.udfvalue,
        )
        .join(Sample, Sample.processid == ArtifactSampleMap.processid)
        .join(Project, Project.projectid == Sample.projectid)
        .outerjoin(
            species_udf,
            (species_udf.c.sampleid == Sample.sampleid) & (species_udf.c.udfname == "Species"),
        )
        .where(ArtifactSampleMap.artifactid.in_(artifact_ids))
    ).all()

    result: dict[int, list[tuple[int, str | None]]] = defaultdict(list)
    for artifactid, sample_processid, project_name, species in rows:
        label = species if species and species != "Not Applicable" else project_name
        result[artifactid].append((sample_processid, label))
    return dict(result)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def build_ont_sequencing_run_rows(session: Session) -> list[dict[str, Any]]:
    """Build one display-ready row per ONT sequencing run."""
    runs = [
        run
        for run in get_sequencing_processes(session, _ont_sequencing_type_ids(session))
        if run.luid not in ONT_SEQUENCING_RUNIDS_TO_EXCLUDE
    ]
    if not runs:
        return []

    run_ids = [run.processid for run in runs]
    pools_by_run = {
        processid: list(dict.fromkeys(artifact_ids))
        for processid, artifact_ids in _all_input_artifacts_by_process(session, run_ids).items()
    }
    pool_ids = sorted({artifactid for ids in pools_by_run.values() for artifactid in ids})

    # Pool -> the pooling step that made it -> its inputs, the libraries.
    pooling_by_pool = _producer_by_artifact(session, pool_ids)
    libraries_by_pooling = _all_input_artifacts_by_process(
        session,
        sorted({process.processid for process in pooling_by_pool.values()}),
    )
    library_ids = sorted({artifactid for ids in libraries_by_pooling.values() for artifactid in ids})
    prep_by_library = _producer_by_artifact(session, library_ids)

    run_udfs = _load_process_udfs(session, run_ids, ONT_RUN_PROCESS_UDFS)
    prep_udfs = _load_process_udfs(
        session,
        sorted({process.processid for process in prep_by_library.values()}),
        ONT_PREP_PROCESS_UDFS,
    )
    # A pool can carry the name itself if a run is ever loaded straight from
    # a library, so read both levels.
    artifact_udfs = _load_artifact_udfs(session, sorted(set(pool_ids) | set(library_ids)), {"Experiment Name"})
    pool_names = _load_artifact_names(session, pool_ids)
    samples_by_pool = _load_artifact_samples(session, pool_ids)
    operator_initials = _load_operator_initials(session, run_ids)

    rows: list[dict[str, Any]] = []
    for run in runs:
        pools = pools_by_run.get(run.processid, [])
        libraries: list[int] = []
        for pool_id in pools:
            pooling = pooling_by_pool.get(pool_id)
            if pooling is not None:
                libraries.extend(libraries_by_pooling.get(pooling.processid, []))
        preps = list(
            dict.fromkeys(
                prep_by_library[library_id].processid
                for library_id in libraries
                if library_id in prep_by_library
            )
        )

        samples: dict[int, str | None] = {}
        for pool_id in pools:
            for sample_processid, label in samples_by_pool.get(pool_id, []):
                samples.setdefault(sample_processid, label)

        udfs = run_udfs.get(run.processid, {})
        rows.append(
            {
                "seq_limsid": run.luid,
                "Seq Date": run.daterun,
                "Operator": operator_initials.get(run.processid),
                "Experiment Name": _join_unique(
                    artifact_udfs.get(artifactid, {}).get("Experiment Name")
                    for artifactid in [*pools, *libraries]
                ),
                "Pool": _join_unique(pool_names.get(pool_id) for pool_id in pools),
                "Species": _join_unique(samples.values()),
                "Sample Count": len(samples),
                "Flow Cell ID": udfs.get("Flow cell ID"),
                "Flow Cell Type": udfs.get("Flow cell type"),
                "Kit Type": udfs.get("Kit type"),
                "Total Input (ng)": _coerce_float(udfs.get("Total Input Amount (ng)")),
                "Prep Input (ng)": _join_unique(
                    prep_udfs.get(prep_id, {}).get("Input amount to prep (ng)") for prep_id in preps
                ),
                "Data Yield (Gb)": _coerce_float(udfs.get("Estimated Data Yield (Gb)")),
                "N50 (kb)": _n50_kb(udfs),
                "Comment": udfs.get("Comment"),
            }
        )
    return rows
