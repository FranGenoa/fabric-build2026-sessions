"""Deploy the Microsoft Build sessions analytics solution into a Microsoft Fabric workspace.

Idempotent steps:
  1. Ensure the target workspace exists (created on the given capacity if missing).
  2. Ensure a schema-enabled Lakehouse exists inside that workspace.
  3. Publish every item definition under ./item-definitions with microsoft/fabric-cicd,
     rebinding the hard-coded source GUIDs to this workspace and lakehouse
     (see item-definitions/parameter.yml).
  4. Optionally run the two notebooks in order to load data and build the
     gold-layer star schema that the Direct Lake semantic model reads.

Prerequisites:
  - Python 3.10+ and `pip install -r requirements.txt`
  - Azure CLI signed in:  az login
  - A Fabric capacity you can use and permission to create workspaces.

Configuration via environment variables (only the capacity is required):
  FABRIC_CAPACITY_NAME   (required) Name of the Fabric/Power BI capacity to bind.
  FABRIC_WORKSPACE_NAME  (default "Build_Deploy")
  FABRIC_LAKEHOUSE_NAME  (default "MSFT_Build_LH")
  FABRIC_ENVIRONMENT     (default "PROD") fabric-cicd environment label.
  RUN_NOTEBOOKS          (default "true") set "false" to skip running notebooks.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import requests
from azure.identity import AzureCliCredential
from fabric_cicd import FabricWorkspace, append_feature_flag, publish_all_items

FABRIC_API = "https://api.fabric.microsoft.com/v1"
SCOPE = "https://api.fabric.microsoft.com/.default"
REPO_DIR = Path(__file__).resolve().parent / "item-definitions"

WORKSPACE_NAME = os.environ.get("FABRIC_WORKSPACE_NAME", "Build_Deploy")
LAKEHOUSE_NAME = os.environ.get("FABRIC_LAKEHOUSE_NAME", "MSFT_Build_LH")
CAPACITY_NAME = os.environ.get("FABRIC_CAPACITY_NAME")
ENVIRONMENT = os.environ.get("FABRIC_ENVIRONMENT", "PROD")
RUN_NOTEBOOKS = os.environ.get("RUN_NOTEBOOKS", "true").strip().lower() in ("1", "true", "yes")

ITEM_TYPES_IN_SCOPE = ["Notebook", "DataPipeline", "SemanticModel", "Report"]
NOTEBOOK_RUN_ORDER = ["build_session_acquisition", "build_session_dimensional_model"]

_credential = AzureCliCredential()


def _headers() -> dict:
    token = _credential.get_token(SCOPE).token
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


def _get_all(path: str) -> list:
    """GET a Fabric collection, following continuation links."""
    items: list = []
    url = f"{FABRIC_API}{path}"
    while url:
        resp = requests.get(url, headers=_headers())
        resp.raise_for_status()
        body = resp.json()
        items.extend(body.get("value", []))
        url = body.get("continuationUri")
    return items


def _wait_for_operation(resp: requests.Response) -> None:
    """Poll a long-running operation (HTTP 202) until it reaches a terminal state."""
    op_url = resp.headers.get("Location")
    retry_after = int(resp.headers.get("Retry-After", 5))
    while op_url:
        time.sleep(retry_after)
        poll = requests.get(op_url, headers=_headers())
        poll.raise_for_status()
        status = poll.json().get("status", "").lower()
        if status in ("succeeded", "completed"):
            return
        if status in ("failed", "cancelled"):
            raise RuntimeError(f"Operation {status}: {poll.text}")
        retry_after = int(poll.headers.get("Retry-After", retry_after))


def _post(path: str, payload: dict | None = None) -> dict:
    resp = requests.post(f"{FABRIC_API}{path}", headers=_headers(), json=payload)
    if resp.status_code == 202:
        _wait_for_operation(resp)
        return {}
    if resp.status_code not in (200, 201):
        resp.raise_for_status()
    return resp.json() if resp.text else {}


def ensure_capacity_id() -> str:
    capacities = _get_all("/capacities")
    match = next((c for c in capacities if c.get("displayName") == CAPACITY_NAME), None)
    if not match:
        available = ", ".join(sorted(c.get("displayName", "?") for c in capacities)) or "(none visible)"
        sys.exit(f"Capacity '{CAPACITY_NAME}' not found. Available: {available}")
    return match["id"]


def ensure_workspace(capacity_id: str) -> str:
    existing = next((w for w in _get_all("/workspaces") if w.get("displayName") == WORKSPACE_NAME), None)
    if existing:
        print(f"Workspace '{WORKSPACE_NAME}' already exists ({existing['id']}).")
        return existing["id"]
    print(f"Creating workspace '{WORKSPACE_NAME}'...")
    _post("/workspaces", {"displayName": WORKSPACE_NAME, "capacityId": capacity_id})
    workspace = next((w for w in _get_all("/workspaces") if w.get("displayName") == WORKSPACE_NAME), None)
    if not workspace:
        sys.exit("Workspace creation reported success but the workspace was not found.")
    print(f"  created ({workspace['id']}).")
    return workspace["id"]


def wait_for_sql_endpoint(workspace_id: str, lakehouse_id: str) -> None:
    """Block until the lakehouse SQL endpoint is provisioned.

    fabric-cicd reads the lakehouse 'sqlendpoint' attribute while scanning deployed
    items, and that attribute is populated asynchronously after creation.
    """
    print("Waiting for the lakehouse SQL endpoint to be provisioned...")
    for _ in range(60):  # up to ~10 minutes
        resp = requests.get(
            f"{FABRIC_API}/workspaces/{workspace_id}/lakehouses/{lakehouse_id}", headers=_headers()
        )
        resp.raise_for_status()
        props = resp.json().get("properties", {}).get("sqlEndpointProperties", {})
        if props.get("provisioningStatus") == "Success" and props.get("id"):
            print("  SQL endpoint ready.")
            return
        time.sleep(10)
    sys.exit("Timed out waiting for the lakehouse SQL endpoint to provision.")


def ensure_lakehouse(workspace_id: str) -> str:
    items = _get_all(f"/workspaces/{workspace_id}/items?type=Lakehouse")
    existing = next((i for i in items if i.get("displayName") == LAKEHOUSE_NAME), None)
    if existing:
        print(f"Lakehouse '{LAKEHOUSE_NAME}' already exists ({existing['id']}).")
        wait_for_sql_endpoint(workspace_id, existing["id"])
        return existing["id"]
    print(f"Creating schema-enabled lakehouse '{LAKEHOUSE_NAME}'...")
    _post(
        f"/workspaces/{workspace_id}/lakehouses",
        {"displayName": LAKEHOUSE_NAME, "creationPayload": {"enableSchemas": True}},
    )
    items = _get_all(f"/workspaces/{workspace_id}/items?type=Lakehouse")
    lakehouse = next((i for i in items if i.get("displayName") == LAKEHOUSE_NAME), None)
    if not lakehouse:
        sys.exit("Lakehouse creation reported success but the lakehouse was not found.")
    print(f"  created ({lakehouse['id']}).")
    wait_for_sql_endpoint(workspace_id, lakehouse["id"])
    return lakehouse["id"]


def publish(workspace_id: str, lakehouse_id: str) -> None:
    # parameter.yml resolves "$ENV:TARGET_LAKEHOUSE_ID" from this os.environ key
    # (the env-var feature flag matches keys literally prefixed with "$ENV:").
    # Uppercase because Windows normalizes os.environ keys to uppercase.
    os.environ["$ENV:TARGET_LAKEHOUSE_ID"] = lakehouse_id
    append_feature_flag("enable_environment_variable_replacement")
    print("Publishing item definitions with fabric-cicd...")
    workspace = FabricWorkspace(
        workspace_id=workspace_id,
        environment=ENVIRONMENT,
        repository_directory=str(REPO_DIR),
        item_type_in_scope=ITEM_TYPES_IN_SCOPE,
        token_credential=_credential,
    )
    publish_all_items(workspace)


def run_notebook(workspace_id: str, notebook_id: str) -> None:
    resp = requests.post(
        f"{FABRIC_API}/workspaces/{workspace_id}/items/{notebook_id}/jobs/instances?jobType=RunNotebook",
        headers=_headers(),
    )
    if resp.status_code not in (200, 202):
        resp.raise_for_status()
    job_url = resp.headers.get("Location")
    retry_after = int(resp.headers.get("Retry-After", 10))
    transient_failures = 0
    while job_url:
        time.sleep(retry_after)
        try:
            poll = requests.get(job_url, headers=_headers())
            poll.raise_for_status()
        except requests.RequestException as exc:
            # The job-status endpoint occasionally returns transient 5xx/403 errors
            # while a run is in progress. Keep polling rather than aborting a
            # notebook run that is still going.
            transient_failures += 1
            if transient_failures > 40:
                raise RuntimeError(f"Giving up polling notebook job after repeated errors: {exc}") from exc
            retry_after = 15
            continue
        transient_failures = 0
        status = poll.json().get("status", "")
        if status == "Completed":
            return
        if status in ("Failed", "Cancelled", "Deduped"):
            raise RuntimeError(f"Notebook job ended with status '{status}': {poll.text}")
        retry_after = int(poll.headers.get("Retry-After", retry_after))


def run_notebooks(workspace_id: str) -> None:
    notebooks = {i["displayName"]: i["id"] for i in _get_all(f"/workspaces/{workspace_id}/items?type=Notebook")}
    for name in NOTEBOOK_RUN_ORDER:
        notebook_id = notebooks.get(name)
        if not notebook_id:
            sys.exit(f"Notebook '{name}' not found in the workspace after publish.")
        print(f"Running notebook '{name}'...")
        run_notebook(workspace_id, notebook_id)
        print(f"  '{name}' completed.")


def main() -> None:
    if not CAPACITY_NAME:
        sys.exit("Set FABRIC_CAPACITY_NAME to the name of a Fabric capacity you can use.")
    print(f"Workspace : {WORKSPACE_NAME}")
    print(f"Lakehouse : {LAKEHOUSE_NAME}")
    print(f"Capacity  : {CAPACITY_NAME}\n")

    capacity_id = ensure_capacity_id()
    workspace_id = ensure_workspace(capacity_id)
    lakehouse_id = ensure_lakehouse(workspace_id)
    publish(workspace_id, lakehouse_id)

    if RUN_NOTEBOOKS:
        run_notebooks(workspace_id)
    else:
        print("Skipping notebook runs (RUN_NOTEBOOKS=false); run them manually to load data.")

    print("\nDone. Open the workspace in Fabric to explore the model and report.")


if __name__ == "__main__":
    main()
