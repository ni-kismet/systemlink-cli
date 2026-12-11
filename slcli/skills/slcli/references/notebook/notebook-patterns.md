# Notebook Patterns

Annotated examples of common SystemLink notebook patterns.

⚠️ **Important:** The Python client mixes Pythonic `snake_case` method names with `camelCase` request-model field names.
See [overview.md](./overview.md) for details on this quirk and other client ergonomics issues. Always verify the
request model constructor signature before using — intuitive Python names will **not** work.

## Contents

- [Pattern 1: Systems Grid Column Report](#pattern-1-systems-grid-column-report)
- [Pattern 2: Test Data Analysis](#pattern-2-test-data-analysis)
- [Pattern 3: Scalar Output](#pattern-3-scalar-output)
- [Pattern 4: Dashboard Report with Enum and Result Query Inputs](#pattern-4-dashboard-report-with-enum-and-result-query-inputs)

---

## Pattern 1: Systems Grid Column Report

This is the most common pattern. The notebook queries system data and returns
a `data_frame` output that the Systems Grid can display as a column.

### Full annotated example (Package Version)

**Cell 1 — Imports description (markdown)**

```markdown
### Imports

Import Python modules for executing the notebook.

- Pandas is used for building and handling dataframes.
- Scrapbook is used for recording data for the Notebook Execution Service.
- SystemsApi is an NI provided package for communicating with the SystemLink Systems service.
```

**Cell 2 — Imports (code)**

```python
import re
import pandas as pd
import scrapbook as sb

from systemlink.clients.nisysmgmt.api.systems_api import SystemsApi
from systemlink.clients.nisysmgmt.models.query_systems_request import QuerySystemsRequest
```

**Cell 3 — Parameters description (markdown)**

```markdown
### Parameters

- `group_by`: The property by which data is grouped. For the data to appear
  as a column in the Systems Grid, we must support 'System' here.
- `package`: The Package Name of the software to display the version of.
- `systems_filter`: A filter specifying which systems to query.
  An empty filter matches all systems.
```

**Cell 4 — Parameters (code, with metadata)**

The code cell declares variables with defaults:

```python
group_by = "System"
package = "ni-daqmx"
systems_filter = ""
```

The cell metadata must include:

```json
{
  "papermill": {
    "parameters": {
      "group_by": "System",
      "package": "ni-daqmx",
      "systems_filter": ""
    }
  },
  "systemlink": {
    "namespaces": [],
    "outputs": [
      {
        "display_name": "Package Version",
        "id": "package_version",
        "type": "data_frame"
      }
    ],
    "parameters": [
      {
        "display_name": "Group by",
        "id": "group_by",
        "type": "string"
      },
      {
        "display_name": "Package",
        "id": "package",
        "type": "string"
      },
      {
        "display_name": "Systems Filter",
        "id": "systems_filter",
        "type": "string"
      }
    ],
    "version": 2
  },
  "tags": ["parameters"]
}
```

**Cell 5 — Query description (markdown)**

```markdown
### Query for Systems with the specified package and get the Package Version
```

**Cell 6 — Query (code)**

```python
api = SystemsApi()

def _escape_filter_value(value: str) -> str:
    """Escape backslashes first, then quotes, for safe quoted filter literals."""
    return value.replace("\\", "\\\\").replace('"', '\\"')

def _validate_package_name(value: str) -> str:
    normalized = value.strip()
    if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?", normalized):
        raise ValueError("package must only contain letters, numbers, dot, dash, or underscore")
    return normalized

def _validate_filter_fragment(value: str) -> str:
    normalized = value.strip()
    if not normalized:
        return "!string.IsNullOrEmpty(id)"
    if not re.fullmatch(r'[A-Za-z0-9_ ."\-()\[\],:&|=!<>]*', normalized):
        raise ValueError("systems_filter contains unsupported characters")
    return normalized

safe_package = _escape_filter_value(_validate_package_name(package))
base_filter = _validate_filter_fragment(systems_filter)

projection = (
    f'new(id, packages.data["{safe_package}"].displayversion, '
    f'packages.data["{safe_package}"].version)'
)
filter = base_filter + f' && packages.data.keys.Contains("{safe_package}")'

query_sys_request = QuerySystemsRequest(skip=0, projection=projection, filter=filter)
query_result = api.get_systems_by_query(query=query_sys_request)
data = await query_result
```

**Cell 7 — Dataframe description (markdown)**

```markdown
### Extract Package data from query results and create pandas dataframe
```

**Cell 8 — Dataframe (code)**

```python
pkg_version = { item['id'] : item['displayversion'] for item in data.data }
df = pd.DataFrame.from_dict(pkg_version, orient='index', columns=['Package Version'])
df
```

**Cell 9 — Output description (markdown)**

```markdown
### Convert dataframe to result format that the Systems Grid can interpret
```

**Cell 10 — Output with sb.glue (code)**

```python
df_dict = {
    'columns': ['minion id', 'package version'],
    'values': df.reset_index().values.tolist()
}

result = [{
    "display_name": "Package Version",
    "id": "package_version",
    "type": "data_frame",
    "data": df_dict
}]

sb.glue('result', result)
```

**Cell 11 — Usage instructions (markdown)**

```markdown
### View the output of this report in the Systems Grid

1. Upload this notebook to the reports folder in SystemLink Jupyter
2. From the Systems page, press the edit grid button
3. Press '+ ADD' and select 'Notebook' as the data source
4. Select this report, choose 'Package Version' as the output
5. Enter the package name and update interval
6. Enter a column name and press Done
```

---

## Pattern 2: Test Data Analysis

Query test results and return a summary. Uses `nisystemlink.clients.testmonitor`.
The Test Data Analysis interface passes the selected results as `result_ids`
(`string[]`); declare it even when the notebook adds its own filters.

**⚠️ API Quirk:** Request models in the TestMonitor client use camelCase field names.
Constructor calls like `CreateResultRequest(programName="...", fileIds=[...])` are required.
Using intuitive Python `snake_case` names will fail.

**Parameters cell metadata:**

```json
{
  "papermill": {
    "parameters": {
      "group_by": "System",
      "program_name": "",
      "result_ids": [],
      "status_filter": "",
      "systems_filter": ""
    }
  },
  "systemlink": {
    "namespaces": ["ni-testmanagement"],
    "outputs": [
      {
        "display_name": "Test Summary",
        "id": "test_summary",
        "type": "data_frame"
      }
    ],
    "parameters": [
      { "display_name": "Result IDs", "id": "result_ids", "type": "string[]" },
      { "display_name": "Group by", "id": "group_by", "type": "string" },
      {
        "display_name": "Program Name",
        "id": "program_name",
        "type": "string"
      },
      {
        "display_name": "Status Filter",
        "id": "status_filter",
        "type": "string"
      },
      {
        "display_name": "Systems Filter",
        "id": "systems_filter",
        "type": "string"
      }
    ],
    "version": 2
  },
  "tags": ["parameters"]
}
```

**Query pattern:**

The parameters cell assigns every declared parameter:

```python
result_ids = []
group_by = "System"
program_name = ""
status_filter = ""
systems_filter = ""
```

```python
import json

from nisystemlink.clients.testmonitor import TestMonitorClient
from nisystemlink.clients.core import HttpConfigurationManager

config = HttpConfigurationManager.get_configuration()
client = TestMonitorClient(config)

# Restrict the query to selected IDs, then apply the optional status filter.
result_filter = " || ".join(f"id == {json.dumps(result_id)}" for result_id in result_ids)
filters = [f"({result_filter})"] if result_filter else []
if status_filter:
    filters.append(f"status.statusType == {json.dumps(status_filter)}")

results = (
    client.get_results(filter=" && ".join(filters), take=1000)
    if result_ids
    else []
)
```

Import `json` to quote filter values. An empty `result_ids` list returns no results
instead of querying unrelated tests.

**Output pattern:**

```python
result = [{
    "display_name": "Test Summary",
    "id": "test_summary",
    "type": "data_frame",
    "data": {
        "columns": pd.io.json.build_table_schema(df, index=False)["fields"],
        "values": df.values.tolist()
    }
}]
sb.glue('result', result)
```

---

## Pattern 3: Scalar Output

When the notebook returns a single value instead of a table.

**Output metadata:**

```json
{
  "systemlink": {
    "outputs": [
      {
        "display_name": "Total Count",
        "id": "total_count",
        "type": "scalar"
      }
    ]
  }
}
```

**Output code:**

Scalar outputs put the value in `value`, not `data`.

```python
result = [{
    "display_name": "Total Count",
    "id": "total_count",
    "type": "scalar",
    "value": len(df)
}]
sb.glue('result', result)
```

---

## Pattern 4: Dashboard Report with Enum and Result Query Inputs

A version 2 report with a free-text input, a dropdown, and a test result query
builder, returning a table and a scalar. See [metadata.md](./metadata.md) for
the full field reference.

**Parameters cell (code):**

```python
my_input = ""
my_enum = "Day"
my_query = 'startedWithin <= "30.0:0:0"'
```

**Parameters cell metadata:**

```json
{
  "papermill": {
    "parameters": {
      "my_enum": "Day",
      "my_input": "",
      "my_query": "startedWithin <= \"30.0:0:0\""
    }
  },
  "systemlink": {
    "namespaces": ["ni-testmanagement"],
    "outputs": [
      { "display_name": "My Output", "id": "my_output", "type": "data_frame" },
      { "display_name": "My Output2", "id": "my_output2", "type": "scalar" }
    ],
    "parameters": [
      { "display_name": "My Input", "id": "my_input", "type": "string" },
      {
        "display_name": "My Enum",
        "id": "my_enum",
        "options": ["Day", "System", "Test Program", "Operator", "Part Number", "Workspace"],
        "type": "string"
      },
      {
        "default_display": {
          "products_filter": [],
          "results_filter": [
            {
              "queryOperandUnit": "DAYS",
              "queryOperandValue": 30,
              "queryOperator": "LESS_THAN_OR_EQUAL",
              "queryOperatorName": "startedWithin"
            }
          ]
        },
        "display_name": "My Query",
        "id": "my_query",
        "type": "test_monitor_result_query"
      }
    ],
    "version": 2
  },
  "tags": ["parameters"]
}
```

**Output code:**

```python
df = pd.DataFrame({
    "Station": ["Station 1", "Station 2"],
    "Status": ["Running", "Failed"],
})

result = [
    {
        "id": "my_output",
        "type": "data_frame",
        "data": {
            "columns": pd.io.json.build_table_schema(df, index=False)["fields"],
            "values": df.values.tolist(),
        },
    },
    {"id": "my_output2", "type": "scalar", "value": "my output 2"},
]
sb.glue("result", result)
```

Use `my_query` as the Test Monitor result filter and `my_enum` to choose the
grouping. Scaffold this structure with
`notebook_helper.py init --spec SPEC --output FILE`.
