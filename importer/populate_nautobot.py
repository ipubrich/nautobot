# Import Nautobot demo data
# Run with:
# export TOKEN="your_demo_api_token"
# python populate_nautobot.py

import json
import os
import subprocess
import sys
import time
import urllib.request
import urllib.error

BASE = "https://demo.nautobot.com"
TOKEN = os.environ.get("TOKEN")
DEVICE_EXPORT_FILE = "/tmp/nautobot_dcim_device.json"

# UUID of the reusable "Export Object List" job on demo.nautobot.com.
JOB = "deb322fe-ea2f-4129-8dea-7cef38b96c3d"

CONTAINER = os.environ.get("NAUTOBOT_CONTAINER", "14f158360ec6")

if not TOKEN:
    sys.exit("TOKEN is not set. Set your demo API token first.")

MODELS = [
    ("extras", "status"),
    ("ipam", "namespace"),
    ("tenancy", "tenantgroup"),
    ("tenancy", "tenant"),
    ("dcim", "manufacturer"),
    ("extras", "role"),
    ("dcim", "platform"),
    ("dcim", "devicefamily"),
    ("dcim", "devicetype"),
    ("dcim", "locationtype"),
    ("dcim", "location"),
    ("dcim", "rack"),
    ("dcim", "softwareversion"),
    ("dcim", "deviceredundancygroup"),
    ("extras", "externalintegration"),
    ("dcim", "controller"),
    ("dcim", "controllermanageddevicegroup"),
    ("ipam", "vlangroup"),
    ("ipam", "vlan"),
    ("ipam", "prefix"),
    ("dcim", "device"),
    ("dcim", "interface"),
    ("ipam", "ipaddress"),
    
]


def api(url, data=None):
    headers = {"Authorization": f"Token {TOKEN}"}
    body = None

    if data is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(data).encode()

    req = urllib.request.Request(url, data=body, headers=headers)

    try:
        with urllib.request.urlopen(req, timeout=120) as response:
            return json.load(response)
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {e.code}: {detail}") from e


def find_result_id(obj):
    if isinstance(obj, dict):
        jr = obj.get("job_result")

        if isinstance(jr, dict) and jr.get("id"):
            return jr["id"]

        if obj.get("object_type") == "extras.jobresult":
            return obj.get("id")

        for value in obj.values():
            found = find_result_id(value)
            if found:
                return found

    elif isinstance(obj, list):
        for value in obj:
            found = find_result_id(value)
            if found:
                return found

    return None


def import_file(filename, count):
    if not count:
        print("No records to import.")
        return

    subprocess.run(
        ["docker", "cp", filename, f"{CONTAINER}:/tmp/"],
        check=True
    )

    subprocess.run(
        [
            "docker", "exec", "-u", "nautobot", CONTAINER,
            "nautobot-server", "import_objects",
            f"/tmp/{os.path.basename(filename)}",
            "-u", "admin"
        ],
        check=True
    )


def hierarchy_depth(record, parents):
    """Calculate hierarchy depth using parent names."""
    depth = 0
    parent = parents.get(record["name"])
    seen = {record["name"]}

    while parent:
        if parent in seen:
            raise ValueError(f"Parent cycle detected: {parent}")

        seen.add(parent)
        depth += 1
        parent = parents.get(parent)

    return depth


def import_hierarchical(data, app, model):
    """Import hierarchical objects one parent level at a time."""
    records = data.get("records", [])

    if not records:
        print(f"No {model} records to import.")
        return

    parents = {
        record["name"]: (record.get("parent") or {}).get("name")
        for record in records
    }

    levels = {}

    for record in records:
        depth = hierarchy_depth(record, parents)
        levels.setdefault(depth, []).append(record)

    print(
        f"Found {len(records)} {model} records across "
        f"{len(levels)} hierarchy levels.",
        flush=True
    )

    # Import parents before children. Stop immediately if a level fails.
    for depth in sorted(levels):
        level_records = levels[depth]

        level_data = {
            key: value
            for key, value in data.items()
            if key != "records"
        }
        level_data["records"] = level_records

        filename = (
            f"/tmp/nautobot_{app}_{model}_level_{depth}.json"
        )

        with open(filename, "w") as f:
            json.dump(level_data, f)

        print(
            f"\nImporting {model} level {depth}: "
            f"{len(level_records)} records.",
            flush=True
        )

        import_file(filename, len(level_records))


def export_model(app, model):
    print(f"\nExporting {app}.{model}...", flush=True)

    result = api(
        f"{BASE}/api/extras/jobs/{JOB}/run/",
        {"data": {
            "content_type": {
                "app_label": app,
                "model": model
            },
            "export_format": "json",
            "export_fields": ""
        }}
    )

    result_id = find_result_id(result)

    if not result_id:
        raise RuntimeError(f"Could not identify job result: {result}")

    # Wait for export job to finish.
    for _ in range(120):
        status = api(
            f"{BASE}/api/extras/job-results/{result_id}/"
        )

        raw_state = status.get("status", "")
        state = (
            raw_state.get("value", "")
            if isinstance(raw_state, dict)
            else raw_state
        )
        state = state.upper()

        if state in ("SUCCESS", "FAILURE", "ERRORED"):
            break

        time.sleep(2)
    else:
        raise RuntimeError(f"Export timed out for {app}.{model}")

    if state != "SUCCESS":
        raise RuntimeError(
            f"Export failed for {app}.{model}: {status}"
        )

    # Find the file generated by this job.
    url = f"{BASE}/api/extras/file-proxies/?limit=100"
    file_id = None

    while url:
        page = api(url)

        for item in page["results"]:
            jr = item.get("job_result") or {}

            if jr.get("id") == result_id:
                file_id = item["id"]
                break

        if file_id:
            break

        url = page.get("next")

    if not file_id:
        raise RuntimeError(
            f"No export file found for {app}.{model}"
        )

    filename = f"/tmp/nautobot_{app}_{model}.json"
    download_url = (
        f"{BASE}/api/extras/file-proxies/{file_id}/download/"
    )

    req = urllib.request.Request(
        download_url,
        headers={"Authorization": f"Token {TOKEN}"}
    )

    with urllib.request.urlopen(req, timeout=180) as response:
        content = response.read()

    data = json.loads(content)

    # Find models registered in the local Nautobot installation.
    result = subprocess.run(
        [
            "docker", "exec", "-u", "nautobot", CONTAINER,
            "nautobot-server", "shell", "-c",
            "from django.apps import apps; import json; "
            "print(json.dumps([f'{m._meta.app_label}.{m._meta.model_name}' "
            "for m in apps.get_models()]))"
        ],
        capture_output=True,
        text=True,
        check=True
    )

    installed = set(
        json.loads(result.stdout.strip().splitlines()[-1])
    )

    # Remove references to redacted Secrets Groups.
    if app == "extras" and model == "externalintegration":
        for record in data.get("records", []):
            record["secrets_group"] = None

    for record in data.get("records", []):
        if not isinstance(record.get("content_types"), list):
            continue

        original = record["content_types"]

        # The demo VXLAN role references VPN models that the
        # local import process rejects.
        if record.get("name") == "VXLAN":
            record["content_types"] = [
                ct for ct in original
                if ct not in {
                    "vpn.vpntermination",
                    "vpn.vpn"
                }
            ]

        # Remove any other content types not installed locally.
        valid = [
            ct for ct in record["content_types"]
            if ct in installed
        ]

        if valid != record["content_types"]:
            record["content_types"] = valid

        if record["content_types"] != original:
            changed = True

    if changed:
        print(
            f"Adjusted unsupported content type references "
            f"in {app}.{model}.",
            flush=True
        )

    # Save the complete export for reference and transfer.
    with open(filename, "w") as f:
        json.dump(data, f)

    count = len(data.get("records", []))
    print(f"Downloaded {count} records.", flush=True)

    if app == "dcim" and model in ("locationtype", "location"):
        import_hierarchical(data, app, model)

    elif app == "dcim" and model == "device":
        # Keep the original export for the second import.
        # First import devices without primary IP assignments.
        first_pass = json.loads(json.dumps(data))

        for record in first_pass.get("records", []):
            record["primary_ip4"] = None
            record["primary_ip6"] = None

        first_pass_file = (
            "/tmp/nautobot_dcim_device_first_pass.json"
        )

        with open(first_pass_file, "w") as f:
            json.dump(first_pass, f)

        print(
            "First device pass: temporarily excluding primary IPs.",
            flush=True
        )

        import_file(first_pass_file, count)

    else:
        import_file(filename, count)


for app, model in MODELS:
    try:
        export_model(app, model)

    except Exception as error:
        print(
            f"\nSTOPPED at {app}.{model}: {error}",
            file=sys.stderr
        )
        print(
            "Earlier successful imports have been retained.",
            file=sys.stderr
        )
        sys.exit(1)

# Second device pass: restore primary IP assignments.
try:
    print(
        "\nSecond device pass: restoring primary IP assignments.",
        flush=True
    )

    with open(DEVICE_EXPORT_FILE) as f:
        device_data = json.load(f)

    import_file(
        DEVICE_EXPORT_FILE,
        len(device_data.get("records", []))
    )

except Exception as error:
    print(
        f"\nSTOPPED during second device import: {error}",
        file=sys.stderr
    )
    sys.exit(1)

print("\nAll exports and imports completed.")
