Here's a `README.md` suitable for the Git repository. It explains the purpose, prerequisites, configuration, execution and current limitations.

# Nautobot Demo Data Importer

A Python script for exporting selected object data from the public Nautobot demo instance and importing it into a locally running Nautobot installation.

The script uses Nautobot's built-in **Export Object List** job to retrieve data in Nautobot's native JSON import format. It then uses `nautobot-server import_objects` to populate the local instance.

This provides a repeatable way to create a populated Nautobot lab environment for development, testing and learning.

## How it works

The script performs the following operations:

1. Connects to the public Nautobot demo instance using an API token.
2. Runs the reusable Export Object List job for each configured model.
3. Waits for each export job to complete.
4. Locates and downloads the generated JSON file.
5. Checks the local Nautobot installation for registered models.
6. Removes unsupported content type references where necessary.
7. Copies the export into the local Nautobot container.
8. Imports the data using Nautobot's native import command.

Hierarchical objects, such as Location Types and Locations, are imported one parent level at a time to ensure parent records exist before their children.

Devices are imported in two passes to handle the dependency between devices, interfaces and IP addresses.

## Requirements

- Python 3
- Docker and Docker Compose
- A running local Nautobot installation
- Access to the public Nautobot demo API
- A valid API token for the demo instance

The script was developed against Nautobot 3.3.0.

## Configuration

The script uses the following configuration values:

| Variable    | Description                        |
| ----------- | ---------------------------------- |
| `BASE`      | Public Nautobot demo API URL       |
| `TOKEN`     | API token for the demo instance    |
| `JOB`       | UUID of the Export Object List job |
| `CONTAINER` | Local Nautobot Docker container ID |

The default container ID can be overridden using the `NAUTOBOT_CONTAINER` environment variable.

The script expects the demo API token to be supplied through an environment variable rather than hardcoded in the source.

## Running the script

Start the local Nautobot environment first.

From the Nautobot Docker Compose project directory:

```
invoke debug
```

Open a separate terminal on the Ubuntu host and navigate to the directory containing `populate_nautobot.py`.

Set the demo API token:

```
export TOKEN="your_demo_api_token"
```

If necessary, override the default Nautobot container:

```
export NAUTOBOT_CONTAINER="your_container_id"
```

Run the importer:

```
python populate_nautobot.py
```

The script runs through the configured models sequentially and stops if an export or import fails.

## Imported data

The current model list is:

| Application | Models                                                                                                                                                                                       |
| ----------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Extras      | Status, Role                                                                                                                                                                                 |
| IPAM        | Namespace, VLAN Group, VLAN, Prefix, IP Address                                                                                                                                              |
| Tenancy     | Tenant Group, Tenant                                                                                                                                                                         |
| DCIM        | Manufacturer, Platform, Device Family, Device Type, Location Type, Location, Rack, Software Version, Device Redundancy Group, Controller, Controller Managed Device Group, Device, Interface |

The model list is defined in the `MODELS` variable in the Python script.

The order is intentional because many Nautobot objects reference other objects.

## Device import sequence

Devices can reference primary IP addresses, but IP addresses can be assigned to interfaces, which themselves require devices to exist.

To handle this dependency, the script:

1. Exports the complete device dataset.
2. Imports devices with `primary_ip4` and `primary_ip6` temporarily set to `null`.
3. Imports interfaces.
4. Imports IP addresses.
5. Reimports the original device dataset to restore primary IP assignments.

The original device export is retained at:

```
/tmp/nautobot_dcim_device.json
```

## Hierarchical imports

Location Types and Locations contain parent-child relationships.

Importing all records in one operation can fail if a child references a parent that has not yet been created.

The script calculates the hierarchy depth and imports each level separately, starting with the root objects.

## Import behaviour

The script uses Nautobot's native command:

```
nautobot-server import_objects
```

Imports use the `create_update` mode by default.

This means matching objects are updated and missing objects are created.

The script does not delete existing local objects.

If an import fails, Nautobot rolls back that individual import operation. Earlier successful imports are retained.

The script can therefore be rerun after resolving an error, although the complete process will run again.

## Important considerations

This is a **data population tool, not a complete Nautobot migration tool**.

It transfers selected model records, not an entire Nautobot installation.

It does not automatically migrate:

- User accounts and permissions
- API tokens
- Job definitions and custom code
- Configuration settings
- Plugins and plugin configuration
- All possible Nautobot applications and models
- Files and other external dependencies

The local installation must have compatible models and plugins for the imported data.

Some references to models unavailable locally may need to be removed or adjusted before import.

The script currently includes handling for unsupported VPN content type references in the VXLAN role.

## Troubleshooting

The script stops at the first failed export or import and identifies the affected model.

Typical errors include:

| Error                  | Likely cause                                          |
| ---------------------- | ----------------------------------------------------- |
| No matching object     | A referenced object has not been imported             |
| Content type not found | The referenced model or plugin is unavailable locally |
| Parent does not exist  | A hierarchical object was imported before its parent  |
| TOKEN is not set       | The demo API token has not been configured            |
| Import rolled back     | One or more records failed validation                 |

Check the Nautobot job logs for the detailed import error.

Resolve the missing dependency or invalid reference before rerunning.

## Project files

```
populate_nautobot.py
README.md
```

The script creates temporary JSON exports under `/tmp` on the Ubuntu host and copies them into the local Nautobot container for importing.

## Disclaimer

The public Nautobot demo instance is an external demonstration environment. Its data, API availability and job configuration may change.

The importer is intended for lab and development use. Review the target Nautobot instance and its data before running imports against anything other than a disposable or test environment.

One important distinction: this documents the script as it currently stands, not as a complete migration utility.
