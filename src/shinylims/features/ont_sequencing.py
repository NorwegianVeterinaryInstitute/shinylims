'''
ont_sequencing.py - table module containing UI and server logic for the ONT
(Nanopore) sequencing runs table.

A sibling of the Illumina Sequencing page rather than a mode of it: ONT runs
have no Run ID, cluster density or PhiX, and do have flow cell, kit, N50 and
input amounts, so the columns barely overlap. Rows come from
integrations/queries/ont_sequencing.py.
'''

import json

import pandas as pd
from itables.javascript import JavascriptFunction
from itables.widget import ITable
from shiny import reactive, render, ui
from shinywidgets import output_widget, reactive_read, render_widget

from shinylims.features.samples import _seq_limsid_matches, _split_seq_limsids
from shinylims.ui_helpers.table_controls import (
    ALL_COLUMNS_PRESET,
    COLVIS_COLUMN_TEXT,
    DATE_VALUE_RENDERER,
    FILTER_BUILDER_LANGUAGE,
    all_columns_preset_button,
    build_filter_status_bar,
    clear_all_filters_script,
    deselect_all_columns_button,
    export_options,
    filter_state_draw_callback,
    searchbuilder_title_defs,
    truncated_text_renderer,
    visibility_preset_button,
)

# Used in JS identifiers and Shiny input ids (dt_filter_state_<key>, ...), so it
# must stay a valid identifier and differ from the other tables' keys.
TABLE_KEY = "ont_sequencing"

# Fixed sessionStorage key so the table's setup survives a view switch -- see
# the Illumina page (SEQ_TABLE_STATE_KEY) for why it can't key off the widget id.
ONT_SEQ_TABLE_STATE_KEY = "shinylims_ont_sequencing_dt_state"

COLUMN_PRESETS = [
    # What ran, when, who, and how it went.
    ("🏃 Run Overview", [
        "seq_limsid", "Seq Date", "Operator", "Experiment Name", "Species",
        "Sample Count", "Flow Cell Type", "Data Yield (Gb)", "N50 (kb)",
    ]),
    # Output against what went onto the flow cell.
    ("📊 Run Output", [
        "seq_limsid", "Seq Date", "Experiment Name", "Flow Cell Type", "Kit Type",
        "Sample Count", "Total Input (ng)", "Data Yield (Gb)", "N50 (kb)",
    ]),
    # Flow cell, kit and input amounts, for reagent planning and tracing a flow cell.
    ("🧰 Run Setup", [
        "seq_limsid", "Seq Date", "Pool", "Flow Cell ID", "Flow Cell Type",
        "Kit Type", "Total Input (ng)", "Prep Input (ng)", "Sample Count",
    ]),
    # Finding a run by experiment or species, and reading the operator's notes.
    ("🔍 Sample Context", [
        "seq_limsid", "Seq Date", "Experiment Name", "Pool", "Species",
        "Sample Count", "Comment",
    ]),
]

# The table opens with every column showing (the Presets menu's All Columns).
# Only a default -- stateSave restores a returning visitor's own columns over it.
DEFAULT_COLUMN_PRESET = ALL_COLUMNS_PRESET


##############################
# UI ONT SEQ TABLE
##############################

def ont_seq_ui():
    return ui.div(
        clear_all_filters_script(TABLE_KEY),
        ui.output_ui("filter_status_bar_ont_sequencing"),
        output_widget("data_ont_seq", fillable=False),
    )


##############################
# SERVER ONT SEQ TABLE
##############################

def ont_seq_server(ont_seq_df, input):

    related_seq_ids = reactive.Value(None)
    related_filter_label = reactive.Value(None)
    related_filter_source = reactive.Value("samples")

    @reactive.Calc
    def filtered_ont_seq():
        df = ont_seq_df().copy().reset_index(drop=True)
        seq_ids = related_seq_ids.get()
        if seq_ids and "seq_limsid" in df.columns:
            mask = df["seq_limsid"].apply(lambda cell: _seq_limsid_matches(cell, seq_ids))
            df = df[mask].reset_index(drop=True)
        return df

    @render.ui
    def filter_status_bar_ont_sequencing():
        extra = []
        seq_ids = related_seq_ids.get()
        if seq_ids:
            df = ont_seq_df()
            matched = (
                df["seq_limsid"].apply(lambda cell: _seq_limsid_matches(cell, seq_ids)).sum()
                if "seq_limsid" in df.columns
                else 0
            )
            label = related_filter_label.get()
            selection_desc = f" ({label})" if label else ""
            extra.append(
                f"Related runs from selected {related_filter_source.get()}{selection_desc}: "
                f"{matched} runs"
            )
        try:
            raw = input.dt_filter_state_ont_sequencing()
        except Exception:
            raw = None
        return build_filter_status_bar(TABLE_KEY, raw, extra_lines=extra)

    @reactive.Effect
    @reactive.event(input.clear_all_filters_ont_sequencing)
    def _clear_all_filters():
        related_seq_ids.set(None)
        related_filter_label.set(None)
        related_filter_source.set("samples")

    def set_seq_filter(seq_ids, label: str | None = None, source: str = "samples") -> None:
        """Filter to runs related to selected samples or projects."""
        normalized_seq_ids = set()
        for seq_id in seq_ids:
            normalized_seq_ids.update(_split_seq_limsids(seq_id))
        related_seq_ids.set(normalized_seq_ids or None)
        related_filter_label.set(label)
        related_filter_source.set(source)

    def seq_limsids() -> set[str]:
        """Every run LUID on this page, unfiltered (to route cross-links)."""
        df = ont_seq_df()
        ids: set[str] = set()
        if "seq_limsid" in df.columns:
            for value in df["seq_limsid"].dropna():
                ids.update(_split_seq_limsids(value))
        return ids

    @render_widget
    def data_ont_seq():
        dat = filtered_ont_seq()

        if "Seq Date" in dat.columns:
            dat["Seq Date"] = dat["Seq Date"].apply(
                lambda x: x.strftime('%Y-%m-%d') if pd.notna(x) else ''
            )

        def _index(col: str) -> int:
            return dat.columns.get_loc(col) if col in dat.columns else -1

        date_column_index = _index("Seq Date")
        comment_index = _index("Comment")
        species_index = _index("Species")
        experiment_name_index = _index("Experiment Name")

        return ITable(
            dat,
            layout={"topStart": "buttons", "topEnd": "search", "bottomEnd": None},
            lengthMenu=[[200, 500, 1000, -1], [200, 500, 1000, "All"]],
            select=True,
            column_filters="header",
            search={"smart": True},
            stateSave=True,
            stateSaveCallback=JavascriptFunction(f"""
                function(settings, data) {{
                    try {{
                        sessionStorage.setItem('{ONT_SEQ_TABLE_STATE_KEY}', JSON.stringify(data));
                    }} catch (e) {{}}
                }}
            """),
            stateLoadCallback=JavascriptFunction(f"""
                function(settings) {{
                    try {{
                        return JSON.parse(sessionStorage.getItem('{ONT_SEQ_TABLE_STATE_KEY}'));
                    }} catch (e) {{ return null; }}
                }}
            """),
            warn_on_undocumented_option=False,
            classes="nowrap compact hover order-column cell-border",
            scrollY="84vh",
            scrollX=True,
            paging=True,
            scroller=True,
            deferRender=True,
            colReorder=True,
            language=FILTER_BUILDER_LANGUAGE,
            maxBytes=0,
            allow_html=True,
            autoWidth=True,
            keys=True,
            buttons=[
                {'extend': "spacer", 'style': 'bar', 'text': 'Columns'},
                {
                    "extend": "colvis",
                    "text": "Selection",
                    "className": "dt-selection-menu",
                    "collectionLayout": "two-column",
                    "columnText": COLVIS_COLUMN_TEXT,
                },
                {
                    "extend": "collection",
                    "text": "Presets",
                    "className": "dt-preset-menu",
                    "buttons": [
                        all_columns_preset_button(dat.columns, table_key=TABLE_KEY),
                        deselect_all_columns_button(),
                        *(
                            visibility_preset_button(
                                preset_columns,
                                dat.columns,
                                text=preset_text,
                                table_key=TABLE_KEY,
                            )
                            for preset_text, preset_columns in COLUMN_PRESETS
                        ),
                    ],
                },
                {'extend': "spacer", 'style': 'bar', 'text': 'Filter'},
                {"extend": "searchBuilder"},
                {
                    "text": "☑️ Select All Filtered Rows",
                    # Bulk selection fires no select events, so report it explicitly
                    # (see __<key>ReportSelection in filter_state_draw_callback).
                    "action": JavascriptFunction(f"""
                        function(e, dt, node, config) {{
                            dt.rows().deselect();
                            dt.rows({{ search: 'applied' }}).select();
                            if (window.__{TABLE_KEY}ReportSelection) {{
                                window.__{TABLE_KEY}ReportSelection();
                            }}
                        }}
                    """),
                },
                {
                    "text": "🔲 Deselect All Rows",
                    "action": JavascriptFunction(f"""
                        function(e, dt, node, config) {{
                            dt.rows().deselect();
                            Shiny.setInputValue('dt_selected_rows_{TABLE_KEY}', '[]');
                        }}
                    """),
                },
                {'extend': "spacer", 'style': 'bar', 'text': 'View'},
                {
                    "extend": "collection",
                    "text": "View selected",
                    "buttons": [
                        {
                            "text": "🔬 Samples",
                            "titleAttr": "View samples for the selected run rows.",
                            "action": JavascriptFunction("""
                                function(e, dt, node, config) {
                                    Shiny.setInputValue('view_ont_run_samples', Math.random());
                                }
                            """),
                        },
                        {
                            "text": "📁 Projects",
                            "titleAttr": "View projects for the selected run rows.",
                            "action": JavascriptFunction("""
                                function(e, dt, node, config) {
                                    Shiny.setInputValue('view_ont_run_projects', Math.random());
                                }
                            """),
                        },
                    ],
                },
                {'extend': "spacer", 'style': 'bar', 'text': 'Export'},
                {
                    "extend": "collection",
                    "text": "Type",
                    "buttons": [
                        {"extend": "copyHtml5", "exportOptions": export_options(), "text": "Copy to Clipboard"},
                        {
                            "extend": "csvHtml5",
                            "exportOptions": export_options(),
                            "title": "ONT Sequencing Data Export",
                            "text": "Export to CSV",
                        },
                        {
                            "extend": "excelHtml5",
                            "exportOptions": export_options(),
                            "title": "ONT Sequencing Data Export",
                            "text": "Export to Excel",
                        },
                    ],
                },
                {'extend': "spacer", 'style': 'bar'},
            ],
            order=[[max(date_column_index, 0), "desc"]],
            drawCallback=filter_state_draw_callback(
                TABLE_KEY,
                report_row_state=True,
                default_preset=DEFAULT_COLUMN_PRESET,
            ),
            columnDefs=[
                {
                    "targets": comment_index,
                    "className": "left-column",
                    "width": "800px",
                    "render": truncated_text_renderer(max_chars=250, max_width_px=800),
                } if comment_index != -1 else {},
                {"className": "dt-center", "targets": "_all"},
                {
                    "targets": date_column_index,
                    "type": "date",
                    "render": DATE_VALUE_RENDERER,
                } if date_column_index != -1 else {},
                {
                    "targets": species_index,
                    "className": "left-column",
                    "width": "220px",
                    "render": truncated_text_renderer(max_chars=50, max_width_px=220),
                } if species_index != -1 else {},
                {
                    "targets": experiment_name_index,
                    "className": "left-column",
                    "width": "260px",
                    "render": truncated_text_renderer(max_chars=60, max_width_px=260),
                } if experiment_name_index != -1 else {},
            ] + searchbuilder_title_defs(dat.columns),
        )

    def selected_row_indices() -> list[int] | None:
        """Positional indices of the selected rows, or None when nothing is selected.

        Prefers the table's own report over the widget trait, which misses rows
        selected while scrolled out of view (deferRender + scroller).
        """
        try:
            reported = input.dt_selected_rows_ont_sequencing()
        except Exception:
            reported = None
        if reported:
            try:
                indices = json.loads(reported)
            except (TypeError, ValueError):
                indices = None
            if isinstance(indices, list):
                return [i for i in indices if isinstance(i, int)] or None

        try:
            trait_selected = reactive_read(data_ont_seq.widget, "selected_rows")
        except Exception:
            trait_selected = None
        return list(trait_selected) if trait_selected else None

    def get_selected_runs():
        """Return (seq_limsids, run_labels) for the selected run rows, or None."""
        selected = selected_row_indices()
        if not selected:
            return None

        dat = filtered_ont_seq().reset_index(drop=True)
        if "seq_limsid" not in dat.columns:
            return None
        rows = dat.iloc[[i for i in selected if 0 <= i < len(dat)]]

        seq_ids = set()
        for value in rows["seq_limsid"].dropna():
            seq_ids.update(_split_seq_limsids(value))
        if not seq_ids:
            return None

        # ONT runs have no Run ID; the experiment name is what the lab calls a run.
        run_labels = []
        if "Experiment Name" in rows.columns:
            run_labels = [str(v).strip() for v in rows["Experiment Name"].dropna() if str(v).strip()]
        return seq_ids, run_labels

    return {
        "get_selected_runs": get_selected_runs,
        "set_seq_filter": set_seq_filter,
        "seq_limsids": seq_limsids,
    }
