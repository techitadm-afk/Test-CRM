"""
JS DOM contract tests for the dynamic filter UI in reports.js.

Uses a plain Node.js script with jsdom, invoked via subprocess from a Django
TestCase.  This arrangement keeps the JS test in the existing Python test
infrastructure while exercising real browser-DOM behaviour.

Test coverage:
a) Every [data-df-key] element has a matching `name` attribute after renderRow.
b) Every [data-df-key] element has a matching `name` attribute after every
   syncOps swap (input → select and back).
c) For non-AGENT_SUMMARY reports, call_status is NOT in the rendered field list.
"""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from django.test import SimpleTestCase

# Absolute paths – this file lives in apps/reports/tests/.
REPO_ROOT = Path(__file__).resolve().parents[3]  # …/KT-CRM
JS_FILE = REPO_ROOT / "apps/reports/static/reports/admin/reports.js"

# Registry constants used to determine which report columns to inject.
AGENT_SUMMARY = "agent_summary"
ATTEMPT_DISTRIBUTION = "attempt_distribution"
HISTORICAL_SUMMARY = "historical_summary"

REPORT_COLUMNS = {
    AGENT_SUMMARY: [
        "sno", "agent_name", "agent_grade", "team_leader", "language",
        "logged_in_time", "todays_lead_assigned", "todays_lead_claimed",
        "todays_created_leads", "todays_follow_up", "total_calls",
        "answered_calls", "missed_calls", "talktime", "outbound_total_calls",
        "outbound_answered_calls", "outbound_missed_calls", "outbound_talktime",
        "inbound_total_calls", "inbound_answered_calls", "inbound_missed_calls",
        "inbound_talktime", "todays_total_ftd", "todays_total_ftd_amount",
        "ftd_from_todays_assigned", "ftd_amount_from_todays_assigned",
        "call_status", "last_call_time", "remark",
    ],
    ATTEMPT_DISTRIBUTION: [
        "sno", "agent_name", "agent_grade", "team_leader", "lead_claimed",
        "one_attempt", "two_attempt", "three_attempt", "four_attempt",
        "five_plus_attempt",
    ],
    HISTORICAL_SUMMARY: [
        "sno", "agent_name", "team_leader", "historical_lead_assigned",
        "historical_claimed_leads", "historical_created_leads",
        "follow_up_count", "average_calls", "average_answered_calls",
        "average_missed_calls", "average_talktime", "average_outbound_calls",
        "average_outbound_answered_calls", "average_outbound_missed_calls",
        "average_outbound_talktime", "average_inbound_calls",
        "average_inbound_answered_calls", "average_inbound_missed_calls",
        "average_inbound_talktime", "total_ftd", "total_ftd_amount",
        "ftd_from_lead_assigned", "ftd_amount_from_lead_assigned",
    ],
}

COLUMN_LABELS = {
    "agent_name": "Agent Name",
    "agent_grade": "Agent Grade",
    "team_leader": "Team Leader",
    "language": "Language",
    "call_status": "Call Status",
    "source": "Source",
    "lead_claimed": "Lead Claimed",
    "todays_lead_assigned": "Today's Lead Assigned",
    "total_calls": "Total Calls",
    "answered_calls": "Answered Calls",
    "missed_calls": "Missed Calls",
}

FILTER_OPTIONS = {
    "agent_name": [{"value": "agent_1", "label": "Agent One"}],
    "team_leader": [{"value": "tl_1", "label": "Team Leader One"}],
    "agent_grade": [{"value": "G1_WFO", "label": "G1 WFO"}],
    "call_status": [{"value": "answered", "label": "Answered"}],
    "source": [{"value": "website", "label": "Website"}],
    "language": [{"value": "Hindi, English", "label": "Hindi, English"}],
}

# Candidates for node/npm on the host macOS (mounted into the container at /app).
_HOST_NODE_DEFAULTS = [
    "/Users/mac/.nvm/versions/node/v22.22.3/bin/node",
    "/Users/mac/.nvm/versions/node/v20.20.2/bin/node",
    "/Users/mac/.nvm/versions/node/v18.20.8/bin/node",
]
_HOST_NPM_DEFAULTS = [
    "/Users/mac/.nvm/versions/node/v22.22.3/bin/npm",
    "/Users/mac/.nvm/versions/node/v20.20.2/bin/npm",
    "/Users/mac/.nvm/versions/node/v18.20.8/bin/npm",
]


def _find_executable(name, defaults=None):
    """Return an absolute path to the named executable, or None."""
    # Explicit env var takes priority.
    env_key = name.upper() + "_BIN"
    val = os.environ.get(env_key)
    if val and Path(val).is_file():
        return val
    # On PATH (works on macOS host, not inside container).
    in_path = shutil.which(name)
    if in_path:
        return in_path
    # Fall back to known NVM locations on the macOS host.
    if defaults:
        for p in defaults:
            if Path(p).is_file():
                return p
    return None


# When running via "docker compose exec -T web python manage.py test", the
# container has the working tree mounted at /app and the host NVM binaries
# at paths that ARE accessible from inside the container via the volume mount.
_CONTAINER_NVM_NODE = "/app/.nvm/versions/node/v22.22.3/bin/node"
_CONTAINER_NVM_NPM = "/app/.nvm/versions/node/v22.22.3/bin/npm"


def _build_node_script(report_key: str, initial_rows=None) -> str:
    """
    Return the Node.js script (as a string) that mounts the dynamic filter UI
    in jsdom and runs the three assertions.
    """
    columns = REPORT_COLUMNS[report_key]
    columns_json = json.dumps(columns)
    labels_json = json.dumps(COLUMN_LABELS)
    filter_options_json = json.dumps(FILTER_OPTIONS)
    initial_rows_json = json.dumps(initial_rows or [])

    return f"""
'use strict';

const {{ JSDOM }} = require('jsdom');
const fs = require('fs');

// ── 1. Load reports.js into the jsdom window ─────────────────────────────────
const jsContent = fs.readFileSync({str(JS_FILE)!r}, 'utf8');
const dom = new JSDOM('', {{
    runScripts: 'dangerously',
    pretendToBeVisual: true,
    url: 'http://localhost/admin/reports/',
}});
const {{ window }} = dom.window;

// ── 2. jQuery mock ────────────────────────────────────────────────────────────
// jQuery must be a callable function (not just an object) so the script's
//   if (!$ || !$.fn) return;  check passes and $.fn.DataTable is a constructor
//   that returns an object with the methods the script calls.
function createDataTableMock() {{
    return {{
        processing: () => {{}}, ajax: {{ reload: () => {{}} }},
        on: () => {{}}, off: () => {{}},
        page: {{ info: () => ({{ start: 0 }}) }},
        column: () => ({{ nodes: () => [] }}),
    }};
}}
function createJQueryMock() {{
    function jq(sel) {{
        return {{
            DataTable: createDataTableMock,
            select2: () => {{}}, hasClass: () => false,
            on: () => {{}}, off: () => {{}},
            find: () => ({{ on: () => {{}}, select2: () => {{}} }}),
            val: () => '', trigger: () => {{}}, length: 0,
        }};
    }}
    jq.fn = {{
        select2: () => {{}}, DataTable: createDataTableMock,
        hasClass: () => false, on: () => {{}}, off: () => {{}},
    }};
    return jq;
}}
const $ = createJQueryMock();
window.jQuery = window.$ = $;
window.django = {{ jQuery: $ }};

// ── 3. Inject the JSON pokes buildDynamicFilterUI() expects ──────────────────
function addJsonScript(id, data) {{
    const el = window.document.createElement('script');
    el.id = id;
    el.type = 'application/json';
    el.textContent = JSON.stringify(data);
    window.document.body.appendChild(el);
}}

addJsonScript('reports-columns', {columns_json});
addJsonScript('reports-column-labels', {labels_json});
addJsonScript('report-filter-options', {filter_options_json});
addJsonScript('report-filter-rows', {initial_rows_json});
addJsonScript('reports-selected-report', {json.dumps(report_key)});

// ── 4. Build the required DOM scaffolding ────────────────────────────────────
// buildDynamicFilterUI() requires #reports-root and #reports-table (they gate
// the DataTable init at reports.js:225 even though buildDynamicFilterUI itself
// does not use them directly).
const root = window.document.createElement('div');
root.id = 'reports-root';
window.document.body.appendChild(root);

const table = window.document.createElement('table');
table.id = 'reports-table';
window.document.body.appendChild(table);

const rowsWrap = window.document.createElement('div');
rowsWrap.id = 'reports-filter-rows';
window.document.body.appendChild(rowsWrap);

const addBtn = window.document.createElement('button');
addBtn.id = 'reports-filter-add-row';
window.document.body.appendChild(addBtn);

const form = window.document.createElement('form');
form.id = 'report-dynamic-filter-form';
window.document.body.appendChild(form);

// ── 5. Execute reports.js and fire DOMContentLoaded ─────────────────────────
window.eval(jsContent);
window.document.dispatchEvent(new window.Event('DOMContentLoaded'));

// ── 6. Helper: assert every [data-df-key] has a matching name attribute ───────
function assertNameIntegrity(label) {{
    const keyed = window.document.querySelectorAll('[data-df-key]');
    const missing = [];
    keyed.forEach(el => {{
        const key = el.getAttribute('data-df-key');
        const row = el.closest('.reports-filter-row');
        const rowIndex = Array.from(rowsWrap.querySelectorAll('.reports-filter-row')).indexOf(row) + 1;
        const expectedName = key + '_' + rowIndex;
        if (rowIndex < 1 || el.name !== expectedName) {{
            missing.push(
                `[data-df-key='${{key}}'] has name='${{el.name}}' (expected '${{expectedName}}')`
            );
        }}
    }});
    if (missing.length) {{
        console.error('NAME_INTEGRITY_FAIL', label, missing.join(' | '));
        process.exit(1);
    }}
    console.log('NAME_INTEGRITY_OK', label);
}}

function selectedValues(selectEl) {{
    return Array.from(selectEl.selectedOptions || []).map(o => o.value).sort();
}}

function assertRestoredRowsPersist(label) {{
    const rows = Array.from(rowsWrap.querySelectorAll('.reports-filter-row'));
    if (rows.length < 2) {{
        console.error('RESTORE_FAIL', label, 'expected at least 2 rows, got', rows.length);
        process.exit(1);
    }}
    const firstField = rows[0].querySelector('[data-df-key="df_field"]');
    const firstOp = rows[0].querySelector('[data-df-key="df_op"]');
    const firstValue = rows[0].querySelector('[data-df-key="df_value"]');
    const secondField = rows[1].querySelector('[data-df-key="df_field"]');
    const secondOp = rows[1].querySelector('[data-df-key="df_op"]');
    const secondValue = rows[1].querySelector('[data-df-key="df_value"]');
    if (
        firstField.value !== 'agent_name' ||
        firstOp.value !== 'exact' ||
        selectedValues(firstValue).join(',') !== 'agent_1' ||
        firstValue.name !== 'df_value_1' ||
        secondField.value !== 'team_leader' ||
        secondOp.value !== 'ne' ||
        secondValue.value !== 'tl_1' ||
        secondValue.name !== 'df_value_2'
    ) {{
        console.error(
            'RESTORE_FAIL', label,
            JSON.stringify({{
                firstField: firstField.value,
                firstOp: firstOp.value,
                firstValues: selectedValues(firstValue),
                firstValueName: firstValue.name,
                secondField: secondField.value,
                secondOp: secondOp.value,
                secondValue: secondValue.value,
                secondValueName: secondValue.name,
            }})
        );
        process.exit(1);
    }}
    console.log('RESTORE_OK', label);
}}

function assertLanguageCommaValuePersist(label) {{
    const row = rowsWrap.querySelector('.reports-filter-row');
    const field = row.querySelector('[data-df-key="df_field"]');
    const op = row.querySelector('[data-df-key="df_op"]');
    const value = row.querySelector('[data-df-key="df_value"]');
    if (
        field.value !== 'language' ||
        op.value !== 'exact' ||
        selectedValues(value).join('|') !== 'Hindi, English' ||
        value.name !== 'df_value_1'
    ) {{
        console.error(
            'LANGUAGE_COMMA_FAIL', label,
            JSON.stringify({{
                field: field.value,
                op: op.value,
                values: selectedValues(value),
                valueName: value.name,
            }})
        );
        process.exit(1);
    }}
    console.log('LANGUAGE_COMMA_OK', label);
}}

// ── 7. Assert (c) call_status absent for non-agent reports ──────────────────
const reportKey = {json.dumps(report_key)};
if (reportKey !== 'agent_summary') {{
    const fieldSelect = rowsWrap.querySelector(
        '.reports-filter-row select[data-df-key="df_field"]'
    );
    if (!fieldSelect) {{
        console.error('CONFIG_ERROR: could not find df_field select');
        process.exit(1);
    }}
    const options = Array.from(fieldSelect.querySelectorAll('option')).map(o => o.value);
    if (options.includes('call_status')) {{
        console.error(
            'CALL_STATUS_PRESENT',
            'call_status found in field dropdown for',
            reportKey
        );
        process.exit(1);
    }}
    console.log('CALL_STATUS_ABSENT_OK', reportKey);
}}

// ── 8. Assert (a) name integrity after initial renderRow ─────────────────────
assertNameIntegrity('after_initial_renderRow');
const initialRows = {initial_rows_json};
if (initialRows.length >= 2) {{
    assertRestoredRowsPersist('after_initial_restore');
    addBtn.dispatchEvent(new window.Event('click', {{ bubbles: true }}));
    assertNameIntegrity('after_add_row');
    assertRestoredRowsPersist('after_add_row');
}}
if (initialRows.length === 1 && initialRows[0].field === 'language') {{
    assertLanguageCommaValuePersist('after_initial_restore');
    addBtn.dispatchEvent(new window.Event('click', {{ bubbles: true }}));
    assertNameIntegrity('after_add_row');
    assertLanguageCommaValuePersist('after_add_row');
}}

// ── 9. Assert (b) name integrity after syncOps swaps ──────────────────────────
const firstFieldSelect = rowsWrap.querySelector(
    '.reports-filter-row select[data-df-key="df_field"]'
);

// Swap 1: agent_name (selectField) → input replaced with select.
firstFieldSelect.value = 'agent_name';
firstFieldSelect.dispatchEvent(new window.Event('change', {{ bubbles: true }}));
assertNameIntegrity('after_syncOps_input_to_select');

// Swap 2: todays_lead_assigned (numberField) → select replaced with input.
firstFieldSelect.value = 'todays_lead_assigned';
firstFieldSelect.dispatchEvent(new window.Event('change', {{ bubbles: true }}));
assertNameIntegrity('after_syncOps_select_to_input');

// Swap 3: call_status (selectField) → input replaced with select again.
firstFieldSelect.value = 'call_status';
firstFieldSelect.dispatchEvent(new window.Event('change', {{ bubbles: true }}));
assertNameIntegrity('after_syncOps_select_to_select');

console.log('ALL_ASSERTS_PASSED');
process.exit(0);
"""


class ReportFiltersJsContractTests(SimpleTestCase):
    """
    Django TestCase that spawns a Node.js subprocess running a jsdom-based
    DOM contract test for reports.js filter behaviour.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()

        node_bin = _find_executable(
            "node",
            _HOST_NODE_DEFAULTS + [_CONTAINER_NVM_NODE],
        )
        npm_bin = _find_executable(
            "npm",
            _HOST_NPM_DEFAULTS + [_CONTAINER_NVM_NPM],
        )

        if node_bin is None or npm_bin is None:
            raise unittest.SkipTest(
                "node/npm not found in container or host "
                "(set NODE_BIN / NPM_BIN env vars to override)"
            )

        cls._node_bin = node_bin
        cls._npm_bin = npm_bin

        # Install jsdom in a temp directory.
        cls._jsdom_tmp = Path(tempfile.mkdtemp(prefix="jsdom_test_"))

        install = subprocess.run(
            [npm_bin, "install", "--prefix", str(cls._jsdom_tmp), "jsdom"],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if install.returncode != 0:
            raise RuntimeError(
                f"jsdom npm install failed for {cls._jsdom_tmp}\n"
                f"stdout: {install.stdout}\nstderr: {install.stderr}"
            )

    @classmethod
    def tearDownClass(cls):
        subprocess.run(["rm", "-rf", str(cls._jsdom_tmp)], capture_output=True)
        super().tearDownClass()

    def _run_js_test(self, report_key: str, initial_rows=None) -> subprocess.CompletedProcess:
        """Execute the Node.js script for the given report key."""
        script = _build_node_script(report_key, initial_rows=initial_rows)
        script_path = self._jsdom_tmp / "contract_test.js"
        script_path.write_text(script)

        node_modules = self._jsdom_tmp / "node_modules"

        result = subprocess.run(
            [self._node_bin, str(script_path)],
            capture_output=True,
            text=True,
            timeout=30,
            env={**os.environ, "NODE_PATH": str(node_modules)},
        )
        return result

    def test_name_attribute_after_initial_render_row_agent_summary(self):
        """(a) name attribute is set after the initial renderRow for AGENT_SUMMARY."""
        result = self._run_js_test(AGENT_SUMMARY)
        self.assertEqual(
            result.returncode, 0,
            f"JS DOM contract test failed for {AGENT_SUMMARY}.\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )
        self.assertIn("ALL_ASSERTS_PASSED", result.stdout)

    def test_name_attribute_after_initial_render_row_historical_summary(self):
        """(a) name attribute is set after the initial renderRow for HISTORICAL_SUMMARY."""
        result = self._run_js_test(HISTORICAL_SUMMARY)
        self.assertEqual(
            result.returncode, 0,
            f"JS DOM contract test failed for {HISTORICAL_SUMMARY}.\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )
        self.assertIn("ALL_ASSERTS_PASSED", result.stdout)

    def test_name_attribute_after_initial_render_row_attempt_distribution(self):
        """(a) name attribute is set after the initial renderRow for ATTEMPT_DISTRIBUTION."""
        result = self._run_js_test(ATTEMPT_DISTRIBUTION)
        self.assertEqual(
            result.returncode, 0,
            f"JS DOM contract test failed for {ATTEMPT_DISTRIBUTION}.\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )
        self.assertIn("ALL_ASSERTS_PASSED", result.stdout)

    def test_call_status_absent_for_non_agent_reports(self):
        """
        (c) For non-AGENT_SUMMARY reports, call_status is NOT rendered as a
        filter field option.
        """
        for report_key in (HISTORICAL_SUMMARY, ATTEMPT_DISTRIBUTION):
            with self.subTest(report=report_key):
                result = self._run_js_test(report_key)
                stdout = result.stdout
                stderr = result.stderr

                self.assertNotIn(
                    "CALL_STATUS_PRESENT", stdout,
                    f"{report_key} rendered call_status in the field dropdown.\n"
                    f"stdout: {stdout}\nstderr: {stderr}"
                )
                self.assertIn(
                    "CALL_STATUS_ABSENT_OK", stdout,
                    f"Contract assertion did not run for {report_key}.\n"
                    f"stdout: {stdout}\nstderr: {stderr}"
                )

    def test_name_integrity_after_sync_ops_swaps(self):
        """
        (b) name attribute is preserved after every syncOps swap (input→select
        and select→input) for AGENT_SUMMARY.
        """
        result = self._run_js_test(AGENT_SUMMARY)
        stdout = result.stdout
        stderr = result.stderr

        checks = [
            "NAME_INTEGRITY_OK after_initial_renderRow",
            "NAME_INTEGRITY_OK after_syncOps_input_to_select",
            "NAME_INTEGRITY_OK after_syncOps_select_to_input",
            "NAME_INTEGRITY_OK after_syncOps_select_to_select",
        ]
        for check in checks:
            self.assertIn(
                check, stdout,
                f"Missing: {check}\nstdout: {stdout}\nstderr: {stderr}"
            )

        self.assertEqual(
            result.returncode, 0,
            f"Unexpected failure.\nstdout: {stdout}\nstderr: {stderr}"
        )

    def test_restored_multi_row_filters_keep_values_after_add_row(self):
        initial_rows = [
            {"field": "agent_name", "op": "exact", "value": "agent_1", "value2": ""},
            {"field": "team_leader", "op": "ne", "value": "tl_1", "value2": ""},
        ]
        result = self._run_js_test(AGENT_SUMMARY, initial_rows=initial_rows)
        stdout = result.stdout
        stderr = result.stderr

        self.assertIn("RESTORE_OK after_initial_restore", stdout, f"stdout: {stdout}\nstderr: {stderr}")
        self.assertIn("RESTORE_OK after_add_row", stdout, f"stdout: {stdout}\nstderr: {stderr}")
        self.assertEqual(result.returncode, 0, f"stdout: {stdout}\nstderr: {stderr}")

    def test_restored_language_filter_keeps_comma_value_after_add_row(self):
        initial_rows = [
            {"field": "language", "op": "exact", "value": ["Hindi, English"], "value2": ""},
        ]
        result = self._run_js_test(AGENT_SUMMARY, initial_rows=initial_rows)
        stdout = result.stdout
        stderr = result.stderr

        self.assertIn("LANGUAGE_COMMA_OK after_initial_restore", stdout, f"stdout: {stdout}\nstderr: {stderr}")
        self.assertIn("LANGUAGE_COMMA_OK after_add_row", stdout, f"stdout: {stdout}\nstderr: {stderr}")
        self.assertEqual(result.returncode, 0, f"stdout: {stdout}\nstderr: {stderr}")
