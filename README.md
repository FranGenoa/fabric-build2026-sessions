# Microsoft Build Sessions Analytics on Microsoft Fabric

A small, self-contained Microsoft Fabric solution that ingests the Microsoft Build
session catalog, shapes it into a gold-layer star schema, and serves it through a
Direct Lake semantic model and a Power BI report.

Clone the repo, run one script, and you get a fully working workspace.

## What gets deployed

| Item | Type | Purpose |
| --- | --- | --- |
| `build_session_acquisition` | Notebook | Fetches the Build session data and lands it in the lakehouse. |
| `build_session_dimensional_model` | Notebook | Builds `bronze`/`silver`/`gold` schemas and the gold-layer materialized lake views (dimensions, facts, bridges). |
| `Build_Pipeline` | Data pipeline | Orchestration shell for the notebooks. |
| `Build_Semantic_Model` | Semantic model | Direct Lake model over the `gold` schema. |
| `Build_Sessions` | Report | Power BI report bound to the semantic model. |

```mermaid
flowchart LR
    A[build_session_acquisition<br/>notebook] --> L[(MSFT_Build_LH<br/>schema-enabled lakehouse)]
    L --> B[build_session_dimensional_model<br/>notebook]
    B --> G[gold.* views<br/>dims / facts / bridges]
    G --> M[Build_Semantic_Model<br/>Direct Lake]
    M --> R[Build_Sessions<br/>report]
```

## Prerequisites

- **Python 3.10+**
- **Azure CLI** — sign in to the tenant that holds your Fabric capacity:
  ```bash
  az login
  ```
- A **Microsoft Fabric capacity** you can use (any F SKU or a Trial capacity) and
  permission to create a workspace on it.

## Deploy

First install the dependencies:

```bash
pip install -r requirements.txt
```

`deploy.py` is configured entirely through environment variables. **Only
`FABRIC_CAPACITY_NAME` is required** — set it to the name of a Fabric capacity you
can use, then run the script. Everything else falls back to sensible defaults
(see [Configuration](#configuration)).

### Minimal run (uses all defaults)

This deploys into a workspace called `Build_Deploy` with a lakehouse called
`MSFT_Build_LH` and runs the notebooks for you.

**PowerShell (Windows):**

```powershell
$env:FABRIC_CAPACITY_NAME = "my-capacity"
python deploy.py
```

**bash / zsh (macOS, Linux):**

```bash
export FABRIC_CAPACITY_NAME="my-capacity"
python deploy.py
```

### Custom run (override the defaults)

You can override any variable on the same line before `python deploy.py`. For
example, to deploy into a workspace named `Build_Public_Test` on a capacity named
`f2aueast`, and explicitly run the notebooks:

**PowerShell (Windows)** — separate each assignment with a semicolon:

```powershell
$env:FABRIC_WORKSPACE_NAME = "Build_Public_Test"; $env:FABRIC_CAPACITY_NAME = "f2aueast"; $env:RUN_NOTEBOOKS = "true"; python deploy.py
```

**bash / zsh (macOS, Linux)** — inline env vars, no semicolons needed:

```bash
FABRIC_WORKSPACE_NAME="Build_Public_Test" FABRIC_CAPACITY_NAME="f2aueast" RUN_NOTEBOOKS="true" python deploy.py
```

> **Note:** In PowerShell, `$env:` variables you set this way persist for the rest
> of your terminal session, so on later runs you can simply call `python deploy.py`
> again without re-setting them. The bash/zsh inline form above only applies to that
> single command.

That's it. The script is idempotent — running it again reuses anything that already
exists, so it's safe to re-run after a failure or to refresh the data.

### Configuration

All settings are read from environment variables; only the capacity is required.

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `FABRIC_CAPACITY_NAME` | yes | – | Name of the Fabric/Power BI capacity to bind the workspace to. |
| `FABRIC_WORKSPACE_NAME` | no | `Build_Deploy` | Workspace to create or reuse. |
| `FABRIC_LAKEHOUSE_NAME` | no | `MSFT_Build_LH` | Schema-enabled lakehouse to create or reuse. |
| `FABRIC_ENVIRONMENT` | no | `PROD` | fabric-cicd environment label. |
| `RUN_NOTEBOOKS` | no | `true` | Set `false` to publish only and run the notebooks yourself. |

## How it works

`deploy.py` runs entirely off a single `az login` and the Fabric REST API:

1. Looks up the capacity by name and **creates the workspace** on it (if missing).
2. **Creates a schema-enabled lakehouse** (`creationPayload.enableSchemas = true`).
   This must exist before publish because the notebooks create a `gold` schema and
   the Direct Lake model reads `gold.*` — and fabric-cicd does not manage lakehouse
   schemas.
3. **Publishes the item definitions** with [microsoft/fabric-cicd](https://github.com/microsoft/fabric-cicd),
   rebinding every source GUID via [`item-definitions/parameter.yml`](item-definitions/parameter.yml):
   - source workspace id &rarr; the new workspace (`$workspace.$id`)
   - source lakehouse id &rarr; the new lakehouse (injected at runtime through the
     `$ENV:target_lakehouse_id` environment-variable replacement)
   - report connection string &rarr; rebound to the new workspace and the freshly
     deployed semantic model (`$items.SemanticModel.Build_Semantic_Model.$id`)
4. **Runs the two notebooks** in order to populate the lakehouse and build the
   gold-layer star schema.

The Direct Lake model reframes automatically on first query, so the report shows
data as soon as the notebooks finish.

## Notes

- The acquisition notebook pulls session data from an **external source**, so the
  machine running it (the Fabric capacity) needs outbound internet access.
- The report and model only show data **after** the notebooks have run. If you set
  `RUN_NOTEBOOKS=false`, run `build_session_acquisition` then
  `build_session_dimensional_model` from the workspace.
- Choosing a workspace name without spaces keeps the report connection string tidy.

## Clean up

Delete the workspace from the Fabric portal (or via the REST API) to remove
everything this solution created.

## License

[MIT](LICENSE)
