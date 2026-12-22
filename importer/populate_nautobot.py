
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
from urllib.parse import urlencode

BASE = "https://demo.nautobot.com"
TOKEN = os.environ.get("TOKEN")

DEVICE_EXPORT_FILE = "/tmp/nautobot_dcim_device.json"
VIRTUAL_CHASSIS_EXPORT_FILE = "/tmp/nautobot_dcim_virtualchassis.json"

# UUID of the reusable "Export Object List" job on demo.nautobot.com.
JOB = "deb322fe-ea2f-4129-8dea-7cef38b96c3d"

CONTAINER = os.environ.get("NAUTOBOT_CONTAINER", "14f158360ec6")

if not TOKEN:
    sys.exit("TOKEN is not set. Set your demo API token first.")

# Original full import list retained for future use.
# MODELS = [
#     ("extras", "status"),
#     ("ipam", "namespace"),
#     ("tenancy", "tenantgroup"),
#     ("tenancy", "tenant"),
#     ("dcim", "manufacturer"),
#     ("extras", "role"),
#     ("dcim", "platform"),
#     ("dcim", "devicefamily"),
#     ("dcim", "devicetype"),
#     ("dcim", "locationtype"),
#     ("dcim", "location"),
#     ("dcim", "rack"),
#     ("dcim", "softwareversion"),
#     ("dcim", "deviceredundancygroup"),
#     ("extras", "externalintegration"),
#     ("dcim", "controller"),
#     ("dcim", "controllermanageddevicegroup"),
#     ("ipam", "vlangroup"),
#     ("ipam", "vlan"),
#     ("ipam", "prefix"),
#     ("extras", "tag"),
#     ("dcim", "virtualchassis"),
#     ("dcim", "device"),
#     ("dcim", "interface"),
#     ("ipam", "ipaddress"),
# ]

# Resume run: devices and earlier dependencies are already imported.
MODELS = [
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

    if "interface" in filename:
        with open(filename, "r") as f:
            data = json.load(f)

        # Match interfaces by device and name, not module.
        data["match_fields"] = ["device", "name"]

        for record in data.get("records", []):
            record.pop("tags", None)
            record.pop("module", None)

        with open(filename, "w") as f:
            json.dump(data, f)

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


def export_model(app, model, query_string=""):
    print(f"\nExporting {app}.{model}...", flush=True)

    result = api(
        f"{BASE}/api/extras/jobs/{JOB}/run/",
        {"data": {
            "content_type": {
                "app_label": app,
                "model": model
            },
            "query_string": query_string,
            "export_format": "json",
            "export_fields": ""
        }}
    )

    result_id = find_result_id(result)

    if not result_id:
        raise RuntimeError(f"Could not identify job result: {result}")

    # Wait for export job to finish.
    for _ in range(900):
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

        print(f"Export status: {state}", flush=True)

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

    changed = False

    # Remove references to redacted Secrets Groups.
    if (app == "extras" and model == "externalintegration") or (
        app == "dcim" and model == "device"
    ):
        for record in data.get("records", []):
            record["secrets_group"] = None

    # Remove unsupported content type references.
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

    # Save the complete export for reference and second passes.
    with open(filename, "w") as f:
        json.dump(data, f)

    count = len(data.get("records", []))
    print(f"Downloaded {count} records.", flush=True)

    if app == "dcim" and model in ("locationtype", "location"):
        import_hierarchical(data, app, model)

    elif app == "dcim" and model == "virtualchassis":
        # First pass: create Virtual Chassis without master devices.
        first_pass = json.loads(json.dumps(data))

        for record in first_pass.get("records", []):
            record["master"] = None

        first_pass_file = (
            "/tmp/nautobot_dcim_virtualchassis_first_pass.json"
        )

        with open(first_pass_file, "w") as f:
            json.dump(first_pass, f)

        print(
            "First Virtual Chassis pass: excluding master devices.",
            flush=True
        )

        import_file(first_pass_file, count)

    elif app == "dcim" and model == "device":
        # First pass: create devices without circular references.
        first_pass = json.loads(json.dumps(data))

        for record in first_pass.get("records", []):
            record["primary_ip4"] = None
            record["primary_ip6"] = None
            record["local_config_context_data_owner_content_type"] = None
            record["virtual_chassis"] = None

        first_pass_file = (
            "/tmp/nautobot_dcim_device_first_pass.json"
        )

        with open(first_pass_file, "w") as f:
            json.dump(first_pass, f)

        print(
            "First device pass: excluding primary IPs and Virtual Chassis.",
            flush=True
        )

        import_file(first_pass_file, count)

    else:
        import_file(filename, count)


def export_interfaces_in_batches():
    print("\nGetting local device names...", flush=True)

    result = subprocess.run(
        [
            "docker", "exec", "-u", "nautobot", CONTAINER,
            "nautobot-server", "shell", "-c",
            "from nautobot.dcim.models import Device; import json; "
            "print(json.dumps(list(Device.objects.values_list('name', flat=True))))"
        ],
        capture_output=True,
        text=True,
        check=True
    )

    local_names = set(
        json.loads(result.stdout.strip().splitlines()[-1])
    )

    print(f"Found {len(local_names)} local devices.", flush=True)

    # Retrieve demo devices, following API pagination.
    url = f"{BASE}/api/dcim/devices/?limit=200"
    device_ids = []

    while url:
        page = api(url)

        for device in page["results"]:
            if device["name"] in local_names:
                device_ids.append(device["id"])

        url = page.get("next")

    if not device_ids:
        raise RuntimeError("No matching demo devices found locally.")

    print(
        f"Found {len(device_ids)} matching demo devices.",
        flush=True
    )

    batch_size = 10

    for start in range(0, len(device_ids), batch_size):
        batch = device_ids[start:start + batch_size]
        batch_number = start // batch_size + 1
        total_batches = (len(device_ids) + batch_size - 1) // batch_size

        query_string = urlencode(
            [("device", device_id) for device_id in batch]
        )

        print(
            f"\nInterface batch {batch_number}/{total_batches}",
            flush=True
        )

        export_model(
            "dcim",
            "interface",
            query_string=query_string
        )


# First pass: export and import all models in dependency order.
for app, model in MODELS:
    try:
        if (app, model) == ("dcim", "interface"):
            export_interfaces_in_batches()
        else:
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


# Only run the second passes when devices were included in this run.
if ("dcim", "device") not in MODELS:
    print(
        "\nSkipping device and Virtual Chassis second passes.",
        flush=True
    )
    print("\nAll exports and imports completed.")
    sys.exit(0)


# Second device pass: restore primary IP and Virtual Chassis assignments.
try:
    print(
        "\nSecond device pass: restoring primary IP and "
        "Virtual Chassis assignments.",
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


# Second Virtual Chassis pass: restore master device assignments.
try:
    print(
        "\nSecond Virtual Chassis pass: restoring master assignments.",
        flush=True
    )

    with open(VIRTUAL_CHASSIS_EXPORT_FILE) as f:
        vc_data = json.load(f)

    import_file(
        
        VIRTUAL_CHASSIS_EXPORT_FILE,
        len(vc_data.get("records", []))
    )

except Exception as error:
    print(
        f"\nSTOPPED during second Virtual Chassis import: {error}",
        file=sys.stderr
    )
    sys.exit(1)


print("\nAll exports and imports completed.")
