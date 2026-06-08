# DICOM Upload Tool

## Usage

You can run the tool directly with CLI arguments:

```bash
upload_dicom /path/to/dicom-folder \
  --scp-host localhost \
  --scp-port 104 \
  --scp-aet DCM4CHEE \
  --scu-aet PACS \
  --filter '{"PatientID": "XXXX"}'
```

TLS can also be enabled from the CLI:

```bash
upload_dicom /path/to/dicom-folder \
  --scp-host dicom.example.org \
  --scp-port 2762 \
  --scp-aet DCM4CHEE \
  --scu-aet PACS \
  --tls-enabled \
  --ca-file /path/to/ca.pem \
  --server-hostname dicom.example.org
```

If the SCP requires mutual TLS, also pass:

```bash
--cert-file /path/to/client-cert.pem --key-file /path/to/client-key.pem
```

You can also use a TOML config file:

```bash
upload_dicom --config config.toml
```

Example multi-SCP config:

```toml
[[scp_server]]
id = "scp_1"
host = "localhost"
port = 104
aet = "DCM4CHEE"
calling_aet = "PACS"

[[scp_server]]
id = "scp_2"
host = "dicom.example.org"
port = 2762
aet = "DCM4CHEE_TLS"
calling_aet = "PACS_TLS"
tls_enabled = true
ca_file = "/path/to/ca-cert.pem"
verify_peer = true
server_hostname = "dicom.example.org"

[[upload]]
dicom_folder = "/path/to/dicom-folder-for-two-scps"
scp = ["scp_1", "scp_2"]

[[upload]]
dicom_folder = "/path/to/dicom-folder"
filter = { PatientID = "XXXX" }

[[upload]]
dicom_folder = "/path/to/dicom-folder-with-toml-filter"
scp = "scp_2"

[upload.filter]
StudyInstanceUID = "1.2.3.4"
```

Supported filter formats:
- JSON string, for example `filter = '{"PatientID": "1234"}'`
- TOML table, for example `filter = { PatientID = "1234" }`

When an upload entry omits `scp`, the tool defaults to the first configured SCP server and prints one warning.
