from __future__ import annotations

from datetime import datetime

import shinylims.integrations.queries.ont_sequencing as ont_queries
from shinylims.features.ont_sequencing import (
    COLUMN_PRESETS,
    DEFAULT_COLUMN_PRESET,
    ONT_SEQ_TABLE_STATE_KEY,
    TABLE_KEY,
)
from shinylims.integrations.queries._shared import ProcessRecord
from shinylims.integrations.queries.ont_sequencing import (
    ONT_SEQUENCING_COLUMNS,
    ONT_SEQUENCING_RUNIDS_TO_EXCLUDE,
    _n50_kb,
    build_ont_sequencing_run_rows,
)
from shinylims.ui_helpers.table_controls import ALL_COLUMNS_PRESET


def _process(processid: int, luid: str | None = None) -> ProcessRecord:
    return ProcessRecord(
        processid=processid,
        luid=luid or f"24-{processid}",
        daterun=datetime(2026, 12, 15),
        workstatus="COMPLETE",
        techid=None,
        typeid=None,
    )


# ── Page configuration ───────────────────────────────────────────────────────

def test_presets_only_name_columns_the_query_produces():
    for label, columns in COLUMN_PRESETS:
        unknown = [column for column in columns if column not in ONT_SEQUENCING_COLUMNS]
        assert not unknown, f"{label} names columns the query does not build: {unknown}"


def test_table_starts_on_the_all_columns_preset():
    """The toolbar labels the default by name; All Columns is the button that
    re-applies it, so no named preset may reuse that label."""
    assert DEFAULT_COLUMN_PRESET == ALL_COLUMNS_PRESET
    assert ALL_COLUMNS_PRESET not in dict(COLUMN_PRESETS)


def test_table_key_and_state_key_are_not_shared_with_other_tables():
    """The key names JS globals and Shiny inputs (dt_filter_state_<key>, ...):
    sharing one with another table would cross-wire their filters."""
    from shinylims.features.samples import SAMPLES_TABLE_STATE_KEY
    from shinylims.features.sequencing import SEQ_TABLE_STATE_KEY

    assert TABLE_KEY.isidentifier()
    assert TABLE_KEY not in {"samples", "sequencing", "projects"}
    assert ONT_SEQ_TABLE_STATE_KEY not in {SAMPLES_TABLE_STATE_KEY, SEQ_TABLE_STATE_KEY}


# ── Query helpers ────────────────────────────────────────────────────────────

def test_n50_falls_back_to_the_old_field():
    assert _n50_kb({"Estimated N50 (kb)": "15.72"}) == 15.72
    assert _n50_kb({"Estimated N50 (kb) - OLD FIELD": "8.5"}) == 8.5
    assert _n50_kb({"Estimated N50 (kb) - OLD FIELD": "dummy"}) is None


def test_build_rows_returns_empty_without_runs(monkeypatch):
    monkeypatch.setattr(ont_queries, "_ont_sequencing_type_ids", lambda session: [])
    monkeypatch.setattr(ont_queries, "get_sequencing_processes", lambda session, ids: [])
    assert build_ont_sequencing_run_rows(object()) == []


def test_build_rows_skips_excluded_runs(monkeypatch):
    """Only excluded runs: returns before any lineage query (none are patched)."""
    excluded = [_process(index, luid) for index, luid in enumerate(sorted(ONT_SEQUENCING_RUNIDS_TO_EXCLUDE), 1)]
    monkeypatch.setattr(ont_queries, "_ont_sequencing_type_ids", lambda session: [114])
    monkeypatch.setattr(ont_queries, "get_sequencing_processes", lambda session, ids: excluded)
    assert "24-8680" in ONT_SEQUENCING_RUNIDS_TO_EXCLUDE
    assert build_ont_sequencing_run_rows(object()) == []


def test_build_rows_walks_pool_to_libraries_and_prep(monkeypatch):
    """Run 1 has two pools sharing a sample; run 2 has no lineage at all."""
    run1, run2 = _process(1, "24-1"), _process(2, "24-2")
    pooling_a, pooling_b, prep = _process(10), _process(11), _process(20)

    monkeypatch.setattr(ont_queries, "_ont_sequencing_type_ids", lambda session: [114])
    monkeypatch.setattr(ont_queries, "get_sequencing_processes", lambda session, ids: [run1, run2])

    inputs = {1: [100, 101, 100], 10: [200, 201], 11: [202]}
    monkeypatch.setattr(
        ont_queries,
        "_all_input_artifacts_by_process",
        lambda session, ids: {pid: inputs[pid] for pid in ids if pid in inputs},
    )
    producers = {100: pooling_a, 101: pooling_b, 200: prep, 201: prep, 202: prep}
    monkeypatch.setattr(
        ont_queries,
        "_producer_by_artifact",
        lambda session, ids: {aid: producers[aid] for aid in ids if aid in producers},
    )

    def process_udfs(session, ids, names):
        values = {
            1: {"Flow cell ID": "FBH01947", "Kit type": "SQK-RBK114-24",
                "Estimated Data Yield (Gb)": "28", "Estimated N50 (kb)": "15.72",
                "Total Input Amount (ng)": "2400"},
            20: {"Input amount to prep (ng)": "150"},
        }
        return {pid: values[pid] for pid in ids if pid in values}

    monkeypatch.setattr(ont_queries, "_load_process_udfs", process_udfs)
    monkeypatch.setattr(
        ont_queries,
        "_load_artifact_udfs",
        lambda session, ids, names: {aid: {"Experiment Name": "ONT18-260820-KAnd"} for aid in (200, 201, 202)},
    )
    monkeypatch.setattr(
        ont_queries,
        "_load_artifact_names",
        lambda session, ids: {100: "ONT18-Pool1", 101: "ONT18-Pool2"},
    )
    monkeypatch.setattr(
        ont_queries,
        "_load_artifact_samples",
        lambda session, ids: {
            100: [(500, "Escherichia coli"), (501, "Escherichia coli")],
            101: [(501, "Escherichia coli"), (502, "Moritella unknown")],
        },
    )
    monkeypatch.setattr(ont_queries, "_load_operator_initials", lambda session, ids: {1: "CAB"})

    rows = {row["seq_limsid"]: row for row in build_ont_sequencing_run_rows(object())}

    first = rows["24-1"]
    assert list(first) == ONT_SEQUENCING_COLUMNS
    assert first["Pool"] == "ONT18-Pool1, ONT18-Pool2"
    assert first["Experiment Name"] == "ONT18-260820-KAnd"
    assert first["Sample Count"] == 3  # sample 501 is in both pools
    assert first["Species"] == "Escherichia coli, Moritella unknown"
    assert first["Prep Input (ng)"] == "150"
    assert first["Data Yield (Gb)"] == 28.0
    assert first["N50 (kb)"] == 15.72
    assert first["Total Input (ng)"] == 2400.0
    assert first["Operator"] == "CAB"

    second = rows["24-2"]
    assert second["Sample Count"] == 0
    assert second["Pool"] is None
    assert second["Experiment Name"] is None
