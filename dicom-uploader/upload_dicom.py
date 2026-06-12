from __future__ import annotations

import argparse
import json
from logging import INFO
import ssl
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pydicom
from pydicom.dataset import Dataset
from pydicom.multival import MultiValue
from pydicom.sequence import Sequence
from pydicom.uid import ExplicitVRLittleEndian, ImplicitVRLittleEndian, UID, JPEG2000Lossless, JPEGLosslessSV1
from pynetdicom import AE, StoragePresentationContexts, DEFAULT_TRANSFER_SYNTAXES

try:  # pragma: no cover - optional codec modules; imported to help compiled builds include them
    import pydicom.encoders.gdcm  # noqa: F401
except ImportError:
    pass

try:  # pragma: no cover - optional codec modules; imported to help compiled builds include them
    import pydicom.encoders.pylibjpeg  # noqa: F401
except ImportError:
    pass

try:  # pragma: no cover - optional codec modules; imported to help compiled builds include them
    import pydicom.encoders.native  # noqa: F401
except ImportError:
    pass

try:  # pragma: no cover - optional pixel handlers; imported to help compiled builds include them
    import pydicom.pixel_data_handlers.gdcm_handler  # noqa: F401
except ImportError:
    pass

try:  # pragma: no cover - optional pixel handlers; imported to help compiled builds include them
    import pydicom.pixel_data_handlers.pylibjpeg_handler  # noqa: F401
except ImportError:
    pass

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python < 3.11 fallback
    try:
        import tomli as tomllib
    except ImportError as exc:
        raise SystemExit(
            "Missing TOML support. Use Python 3.11+ or install tomli with: pip install tomli"
        ) from exc

try:
    from nested_property import match_item
except ImportError as exc:  # pragma: no cover - import guard for runtime setup
    raise SystemExit(
        "Missing dependency 'nested-property'. Install it with: pip install nested-property"
    ) from exc


@dataclass
class TlsConfig:
    cert_file: Path | None
    key_file: Path | None
    ca_file: Path | None
    verify_peer: bool
    server_hostname: str


@dataclass
class ScpServer:
    id: str
    host: str
    port: int
    aet: str
    calling_aet: str
    tls_config: TlsConfig | None


@dataclass
class UploadJob:
    dicom_folder: Path
    filter_value: dict[str, Any] | str | None
    scp_ids: list[str]


@dataclass
class ResolvedConfig:
    scp_servers: dict[str, ScpServer]
    uploads: list[UploadJob]
    verbose: bool


@dataclass
class SendStats:
    attempted: int = 0
    sent: int = 0
    failed: int = 0


@dataclass
class UploadStats:
    files_found: int = 0
    filter_matched: int = 0
    ready_to_send: int = 0
    missing_sop_class: int = 0
    skipped: int = 0
    unreadable: int = 0
    send_attempted: int = 0
    sent: int = 0
    send_failed: int = 0


REQUESTED_TRANSFER_SYNTAXES = DEFAULT_TRANSFER_SYNTAXES + [ JPEG2000Lossless, JPEGLosslessSV1 ]
UNCOMPRESSED_TRANSFER_SYNTAXES = {str(ExplicitVRLittleEndian), str(ImplicitVRLittleEndian)}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Upload DICOM files from a folder to a remote SCP via C-STORE."
    )
    parser.add_argument("dicom_folder", nargs="?", type=Path, help="Folder containing DICOM files")
    parser.add_argument("--config", type=Path, help="Path to a TOML config file")
    parser.add_argument("--scp-host", help="SCP host")
    parser.add_argument("--scp-port", type=int, help="SCP port")
    parser.add_argument("--scp-aet", help="Called AE title")
    parser.add_argument("--scu-aet", help="Calling AE title")
    parser.add_argument(
        "--tls-enabled",
        action="store_true",
        help="Enable TLS for the SCP association",
    )
    parser.add_argument(
        "--cert-file",
        type=Path,
        help="Client certificate file for TLS",
    )
    parser.add_argument(
        "--key-file",
        type=Path,
        help="Client private key file for TLS",
    )
    parser.add_argument(
        "--ca-file",
        type=Path,
        help="CA certificate bundle used to verify the SCP certificate",
    )
    parser.add_argument(
        "--server-hostname",
        help="TLS server hostname used for certificate verification",
    )
    parser.add_argument(
        "--no-verify-peer",
        action="store_true",
        help="Disable TLS peer verification",
    )
    parser.add_argument(
        "--filter",
        dest="filter_json",
        help="JSON query used with nested_property.match_item to filter instances",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Print per-file success messages",
    )
    return parser.parse_args()


def load_config(config_path: Path | None) -> dict[str, Any]:
    if config_path is None:
        return {}
    if not config_path.exists():
        raise SystemExit(f"Config file does not exist: {config_path}")
    if not config_path.is_file():
        raise SystemExit(f"Config path is not a file: {config_path}")

    try:
        with config_path.open("rb") as handle:
            config = tomllib.load(handle)
    except Exception as exc:
        raise SystemExit(f"Failed to read config file {config_path}: {exc}") from exc

    if not isinstance(config, dict):
        raise SystemExit(f"Config file must decode to a TOML table: {config_path}")
    return config


def parse_tls_config(scp_server: dict[str, Any], host: str, scope: str) -> TlsConfig | None:
    tls_enabled = scp_server.get("tls_enabled", False)
    if not isinstance(tls_enabled, bool):
        raise SystemExit(f"{scope}.tls_enabled must be true or false")
    if not tls_enabled:
        return None

    cert_file = scp_server.get("cert_file")
    key_file = scp_server.get("key_file")
    ca_file = scp_server.get("ca_file")
    verify_peer = scp_server.get("verify_peer", True)
    server_hostname = scp_server.get("server_hostname", host)

    if cert_file is not None and not isinstance(cert_file, str):
        raise SystemExit(f"{scope}.cert_file must be a string path")
    if key_file is not None and not isinstance(key_file, str):
        raise SystemExit(f"{scope}.key_file must be a string path")
    if ca_file is not None and not isinstance(ca_file, str):
        raise SystemExit(f"{scope}.ca_file must be a string path")
    if not isinstance(verify_peer, bool):
        raise SystemExit(f"{scope}.verify_peer must be true or false")
    if server_hostname is not None and not isinstance(server_hostname, str):
        raise SystemExit(f"{scope}.server_hostname must be a string")
    if key_file is not None and cert_file is None:
        raise SystemExit(f"{scope}.key_file requires {scope}.cert_file")

    return TlsConfig(
        cert_file=Path(cert_file) if cert_file else None,
        key_file=Path(key_file) if key_file else None,
        ca_file=Path(ca_file) if ca_file else None,
        verify_peer=verify_peer,
        server_hostname=str(server_hostname),
    )


def parse_scp_server(server_config: dict[str, Any], fallback_id: str, scope: str) -> ScpServer:
    if not isinstance(server_config, dict):
        raise SystemExit(f"{scope} must be a TOML table")

    scp_host = server_config.get("host")
    scp_port = server_config.get("port")
    scp_aet = server_config.get("aet")
    calling_aet = server_config.get("calling_aet")
    scp_id = server_config.get("id", fallback_id)

    missing = [
        name
        for name, value in (
            ("host", scp_host),
            ("port", scp_port),
            ("aet", scp_aet),
            ("calling_aet", calling_aet),
        )
        if value in (None, "")
    ]
    if missing:
        raise SystemExit(
            f"Missing required settings in {scope}: " + ", ".join(missing)
        )

    try:
        port = int(scp_port)
    except (TypeError, ValueError) as exc:
        raise SystemExit(f"Invalid SCP port in {scope}: {scp_port}") from exc

    if not isinstance(scp_id, str) or not scp_id.strip():
        raise SystemExit(f"{scope}.id must be a non-empty string")

    return ScpServer(
        id=scp_id,
        host=str(scp_host),
        port=port,
        aet=str(scp_aet),
        calling_aet=str(calling_aet),
        tls_config=parse_tls_config(server_config, str(scp_host), scope),
    )


def resolve_scp_servers(config: dict[str, Any], args: argparse.Namespace) -> dict[str, ScpServer]:
    scp_servers_config = config.get("scp_server", {})
    if scp_servers_config and not isinstance(scp_servers_config, (list, dict)):
        raise SystemExit("[scp_server] must be a TOML table or [[scp_server]] array of tables")

    cli_scp_config = {
        "host": args.scp_host,
        "port": args.scp_port,
        "aet": args.scp_aet,
        "calling_aet": args.scu_aet,
    }
    has_cli_scp_override = any(value is not None for value in cli_scp_config.values())
    has_cli_tls_override = any(
        value is not None and value is not False
        for value in (
            args.tls_enabled,
            args.cert_file,
            args.key_file,
            args.ca_file,
            args.server_hostname,
            args.no_verify_peer,
        )
    )

    servers: list[ScpServer] = []
    if scp_servers_config:
        server_entries = scp_servers_config if isinstance(scp_servers_config, list) else [scp_servers_config]
        for index, server_config in enumerate(server_entries, start=1):
            scope = "[scp_server]" if isinstance(scp_servers_config, dict) else f"[[scp_server]] entry #{index}"
            default_id = "scp_1" if len(server_entries) == 1 else f"scp_{index}"
            servers.append(parse_scp_server(server_config, default_id, scope))

    if has_cli_scp_override or has_cli_tls_override:
        if len(servers) > 1:
            raise SystemExit(
                "CLI SCP/TLS overrides are ambiguous when multiple SCP servers are configured. "
                "Use the config file entries directly or keep a single configured SCP server."
            )

        base_config = {
            "id": servers[0].id if servers else "scp_1",
            "host": args.scp_host if args.scp_host is not None else (servers[0].host if servers else None),
            "port": args.scp_port if args.scp_port is not None else (servers[0].port if servers else None),
            "aet": args.scp_aet if args.scp_aet is not None else (servers[0].aet if servers else None),
            "calling_aet": args.scu_aet if args.scu_aet is not None else (servers[0].calling_aet if servers else None),
        }
        if servers and servers[0].tls_config is not None:
            base_config["tls_enabled"] = True
            base_config["cert_file"] = str(servers[0].tls_config.cert_file) if servers[0].tls_config.cert_file else None
            base_config["key_file"] = str(servers[0].tls_config.key_file) if servers[0].tls_config.key_file else None
            base_config["ca_file"] = str(servers[0].tls_config.ca_file) if servers[0].tls_config.ca_file else None
            base_config["verify_peer"] = servers[0].tls_config.verify_peer
            base_config["server_hostname"] = servers[0].tls_config.server_hostname
        elif has_cli_tls_override:
            base_config["tls_enabled"] = False

        if args.tls_enabled:
            base_config["tls_enabled"] = True
        if args.cert_file is not None:
            base_config["tls_enabled"] = True
            base_config["cert_file"] = str(args.cert_file)
        if args.key_file is not None:
            base_config["tls_enabled"] = True
            base_config["key_file"] = str(args.key_file)
        if args.ca_file is not None:
            base_config["tls_enabled"] = True
            base_config["ca_file"] = str(args.ca_file)
        if args.server_hostname is not None:
            base_config["tls_enabled"] = True
            base_config["server_hostname"] = args.server_hostname
        if args.no_verify_peer:
            base_config["tls_enabled"] = True
            base_config["verify_peer"] = False

        servers = [parse_scp_server(base_config, str(base_config["id"]), "CLI SCP settings")]

    if not servers:
        raise SystemExit(
            "No SCP server configured. Provide SCP settings via CLI or define [scp_server] or [[scp_server]] in the TOML config."
        )

    servers_by_id: dict[str, ScpServer] = {}
    for server in servers:
        if server.id in servers_by_id:
            raise SystemExit(f"Duplicate SCP server id: {server.id}")
        servers_by_id[server.id] = server

    return servers_by_id


def resolve_upload_scp_ids(
    upload: dict[str, Any],
    index: int,
    servers_by_id: dict[str, ScpServer],
    default_scp_id: str,
) -> list[str]:
    scp_value = upload.get("scp")
    if scp_value is None:
        return [default_scp_id]

    if isinstance(scp_value, str):
        scp_ids = [scp_value]
    elif isinstance(scp_value, list) and all(isinstance(item, str) for item in scp_value):
        scp_ids = scp_value
    else:
        raise SystemExit(f"[upload] entry #{index} scp must be a string or list of strings")

    if not scp_ids:
        raise SystemExit(f"[upload] entry #{index} scp list must not be empty")

    unknown_ids = [scp_id for scp_id in scp_ids if scp_id not in servers_by_id]
    if unknown_ids:
        raise SystemExit(
            f"[upload] entry #{index} references unknown SCP server id(s): {', '.join(unknown_ids)}"
        )

    return scp_ids


def resolve_config(args: argparse.Namespace) -> ResolvedConfig:
    config = load_config(args.config)
    uploads_config = config.get("upload", [])
    if uploads_config and not isinstance(uploads_config, (list, dict)):
        raise SystemExit("[upload] must be a TOML table or [[upload]] array of tables")

    servers_by_id = resolve_scp_servers(config, args)
    default_scp_id = next(iter(servers_by_id))

    resolved_uploads: list[UploadJob] = []
    warned_default_scp = False
    if args.dicom_folder is not None:
        resolved_uploads.append(
            UploadJob(
                dicom_folder=args.dicom_folder,
                filter_value=args.filter_json if args.filter_json is None else str(args.filter_json),
                scp_ids=[default_scp_id],
            )
        )
    elif uploads_config:
        uploads = uploads_config if isinstance(uploads_config, list) else [uploads_config]
        for index, upload in enumerate(uploads, start=1):
            if not isinstance(upload, dict):
                raise SystemExit(f"[upload] entry #{index} must be a TOML table")

            dicom_folder = upload.get("dicom_folder")
            if dicom_folder in (None, ""):
                raise SystemExit(f"[upload] entry #{index} is missing dicom_folder")

            filter_value = upload.get("filter")
            if filter_value is not None and not isinstance(filter_value, (str, dict)):
                raise SystemExit(f"[upload] entry #{index} filter must be a JSON string or TOML table")

            if upload.get("calling_aet") is not None:
                print(
                    f"[WARN] [upload] entry #{index} uses deprecated calling_aet; define it on the referenced scp_server instead.",
                    file=sys.stderr,
                )

            if upload.get("scp") is None and not warned_default_scp:
                print(
                    f"[WARN] Some upload entries omit scp; defaulting them to '{default_scp_id}'.",
                    file=sys.stderr,
                )
                warned_default_scp = True

            resolved_uploads.append(
                UploadJob(
                    dicom_folder=Path(dicom_folder),
                    filter_value=filter_value,
                    scp_ids=resolve_upload_scp_ids(upload, index, servers_by_id, default_scp_id),
                )
            )
    else:
        raise SystemExit(
            "No upload jobs configured. Provide a dicom_folder on the CLI or define an [upload] table or one or more [[upload]] entries."
        )

    return ResolvedConfig(
        scp_servers=servers_by_id,
        uploads=resolved_uploads,
        verbose=args.verbose,
    )


def load_filter(filter_value: dict[str, Any] | str | None) -> dict[str, Any] | None:
    if not filter_value:
        return None

    if isinstance(filter_value, dict):
        return filter_value

    if not isinstance(filter_value, str):
        raise SystemExit("Filter must be a JSON string or TOML table")

    try:
        query = json.loads(filter_value)
    except json.JSONDecodeError as exc:
        raise SystemExit(f"Invalid --filter JSON: {exc}") from exc

    if not isinstance(query, dict):
        raise SystemExit("--filter JSON must decode to an object")

    return query


def matches_filter(dataset: Dataset, query: dict[str, Any] | None) -> bool:
    if query is None:
        return True
    return match_item(dataset, query)


def iter_dicom_files(folder: Path) -> list[Path]:
    if not folder.exists():
        raise SystemExit(f"DICOM folder does not exist: {folder}")
    if not folder.is_dir():
        raise SystemExit(f"DICOM folder is not a directory: {folder}")

    return sorted(p for p in folder.rglob("*") if p.is_file())


def build_requested_transfer_syntaxes(dataset: Dataset) -> list[str]:
    syntaxes: list[str] = REQUESTED_TRANSFER_SYNTAXES.copy()

    transfer_syntax = getattr(getattr(dataset, "file_meta", None), "TransferSyntaxUID", None)
    if transfer_syntax is not None:
        if transfer_syntax not in syntaxes:
            syntaxes.append(str(transfer_syntax))

    return syntaxes


def build_ae(scu_aet: str, sop_class_uid: str, transfer_syntaxes: list[str]) -> AE:
    ae = AE(ae_title=scu_aet)
    for syntax in transfer_syntaxes:
        ae.add_requested_context(sop_class_uid, [syntax])

    return ae


def build_tls_args(tls_config: TlsConfig | None) -> tuple[ssl.SSLContext, str] | None:
    if tls_config is None:
        return None

    ssl_context = ssl.create_default_context(
        ssl.Purpose.SERVER_AUTH,
        cafile=str(tls_config.ca_file) if tls_config.ca_file else None,
    )

    if tls_config.verify_peer:
        ssl_context.check_hostname = True
        ssl_context.verify_mode = ssl.CERT_REQUIRED
    else:
        ssl_context.check_hostname = False
        ssl_context.verify_mode = ssl.CERT_NONE

    if tls_config.cert_file is not None:
        ssl_context.load_cert_chain(
            certfile=str(tls_config.cert_file),
            keyfile=str(tls_config.key_file) if tls_config.key_file else None,
        )

    return ssl_context, tls_config.server_hostname


def open_association(scp_server: ScpServer, sop_class_uid: str, transfer_syntaxes: list[str]):
    ae = build_ae(scp_server.calling_aet, sop_class_uid, transfer_syntaxes)
    return ae.associate(
        scp_server.host,
        scp_server.port,
        ae_title=scp_server.aet,
        tls_args=build_tls_args(scp_server.tls_config),
    )


def get_accepted_syntax(accepted_contexts, sop_class_uid: str, preferred_syntax):
    
    candidate_syntaxes = set()

    for context in accepted_contexts:
        if str(context.abstract_syntax) != str(sop_class_uid):
            continue
        if not context.transfer_syntax:
            continue
        if len(context.transfer_syntax) == 0:
            continue
        if preferred_syntax in context.transfer_syntax:
            return preferred_syntax
        
        candidate_syntaxes.add(context.transfer_syntax[0])
    
    if len(candidate_syntaxes) > 0:
        return candidate_syntaxes.pop()

    return None


def convert_dataset_to_syntax(dataset: Dataset, syntax):
    if getattr(dataset, "file_meta", None) is None or getattr(dataset.file_meta, "TransferSyntaxUID", None) is None:
        return dataset

    current_syntax = UID(str(dataset.file_meta.TransferSyntaxUID))
    target_syntax = UID(str(syntax))

    if current_syntax == target_syntax:
        return dataset

    current_is_uncompressed = str(current_syntax) in UNCOMPRESSED_TRANSFER_SYNTAXES
    target_is_uncompressed = str(target_syntax) in UNCOMPRESSED_TRANSFER_SYNTAXES

    if current_is_uncompressed and target_is_uncompressed:
        dataset.file_meta.TransferSyntaxUID = target_syntax
        dataset.is_little_endian = True
        dataset.is_implicit_VR = target_syntax == ImplicitVRLittleEndian
        return dataset

    if current_syntax.is_compressed and target_is_uncompressed:
        try:
            dataset.decompress()
        except Exception as e:
            raise RuntimeError(
                f"Failed to decompress transfer syntax {current_syntax}: {e}"
            )
        dataset.file_meta.TransferSyntaxUID = target_syntax
        dataset.is_little_endian = True
        dataset.is_implicit_VR = target_syntax == ImplicitVRLittleEndian

    return dataset


def send_dataset(
    dataset: Dataset,
    path: Path,
    scp_server: ScpServer,
    association,
    verbose: bool,
) -> SendStats:
    stats = SendStats(attempted=1)
    if not association.is_established:
        stats.failed = 1
        print(
            f"[ERROR] Association is not established for SCP '{scp_server.id}', "
            f"cannot send {path}",
            file=sys.stderr,
        )
        return stats

    preferred_syntax = getattr(getattr(dataset, "file_meta", None), "TransferSyntaxUID", None)
    accepted_syntax = get_accepted_syntax(
        association.accepted_contexts,
        str(dataset.SOPClassUID),
        preferred_syntax,
    )
    if accepted_syntax is None:
        stats.failed = 1
        print(
            f"[ERROR] SCP '{scp_server.id}' did not accept any presentation context for "
            f"{dataset.SOPClassUID} when sending {path}",
            file=sys.stderr,
        )
        return stats

    try:
        dataset = convert_dataset_to_syntax(dataset, accepted_syntax)
        status = association.send_c_store(dataset)
    except Exception as exc:
        stats.failed = 1
        print(
            f"[ERROR] Failed to prepare or send {path} to SCP '{scp_server.id}': {exc}",
            file=sys.stderr,
        )
        return stats
    if status is None:
        stats.failed = 1
        print(
            f"[ERROR] No C-STORE response for {path}",
            file=sys.stderr,
        )
        return stats

    status_code = int(status.Status)
    if status_code not in {0x0000, 0xB000, 0xB006, 0xB007}:
        stats.failed = 1
        print(
            f"[ERROR] C-STORE failed for {path} with status 0x{status_code:04X}",
            file=sys.stderr,
        )
        return stats

    stats.sent = 1
    if verbose:
        print(f"[OK] Sent {path}")
    return stats


def send_dataset_with_retry(
    dataset: Dataset,
    path: Path,
    scp_server: ScpServer,
    sop_class_uid: str,
    transfer_syntaxes: list[str],
    associations: dict[tuple[str, str, tuple[str, ...]], Any],
    verbose: bool,
) -> SendStats:
    assoc_key = (scp_server.id, sop_class_uid, tuple(transfer_syntaxes))
    association = associations.get(assoc_key)
    if association is None or not association.is_established:
        association = open_association(scp_server, sop_class_uid, transfer_syntaxes)
        associations[assoc_key] = association
        if not association.is_established:
            print(
                f"[ERROR] Failed to establish association to {scp_server.host}:{scp_server.port} "
                f"with called AET '{scp_server.aet}' (scp id '{scp_server.id}') "
                f"for SOP Class {sop_class_uid}",
                file=sys.stderr,
            )

    send_stats = send_dataset(dataset, path, scp_server, association, verbose)
    if send_stats.failed == 0:
        return send_stats

    if association.is_established:
        association.release()

    retry_association = open_association(scp_server, sop_class_uid, transfer_syntaxes)
    associations[assoc_key] = retry_association
    if not retry_association.is_established:
        print(
            f"[ERROR] Retry association failed for SCP '{scp_server.id}' and SOP Class {sop_class_uid}",
            file=sys.stderr,
        )
        return send_stats

    retry_stats = send_dataset(dataset, path, scp_server, retry_association, verbose)
    if retry_stats.failed == 0:
        if verbose:
            print(
                f"[INFO] Retried successfully after reopening association for SCP '{scp_server.id}': {path}"
            )
        return retry_stats

    return retry_stats


def process_upload(upload_job: UploadJob, resolved: ResolvedConfig) -> tuple[UploadStats, dict[str, SendStats]]:
    query = load_filter(upload_job.filter_value)
    stats = UploadStats()
    per_scp_stats = {scp_id: SendStats() for scp_id in upload_job.scp_ids}
    associations: dict[tuple[str, str, tuple[str, ...]], Any] = {}
    announced_uploading = {scp_id: False for scp_id in upload_job.scp_ids}

    try:
        for path in iter_dicom_files(upload_job.dicom_folder):
            stats.files_found += 1
            try:
                header_dataset = pydicom.dcmread(path, stop_before_pixels=True)
            except Exception as exc:
                stats.unreadable += 1
                print(f"[WARN] Skipping unreadable file {path}: {exc}", file=sys.stderr)
                continue

            if not matches_filter(header_dataset, query):
                stats.skipped += 1
                continue

            stats.filter_matched += 1
            if getattr(header_dataset, "SOPClassUID", None) is None:
                stats.missing_sop_class += 1
                print(
                    f"[WARN] File matched filter but has no SOPClassUID and will be skipped: {path}",
                    file=sys.stderr,
                )
                continue

            try:
                dataset = pydicom.dcmread(path)
            except Exception as exc:
                stats.unreadable += 1
                print(
                    f"[WARN] Matched filter but failed to load full dataset {path}: {exc}",
                    file=sys.stderr,
                )
                continue

            stats.ready_to_send += 1
            sop_class_uid = str(dataset.SOPClassUID)
            transfer_syntaxes = build_requested_transfer_syntaxes(dataset)
            for scp_id in upload_job.scp_ids:
                scp_server = resolved.scp_servers[scp_id]
                if not announced_uploading[scp_id]:
                    print(f"Uploading files to SCP '{scp_server.id}' ....")
                    announced_uploading[scp_id] = True
                send_stats = send_dataset_with_retry(
                    dataset=dataset,
                    path=path,
                    scp_server=scp_server,
                    sop_class_uid=sop_class_uid,
                    transfer_syntaxes=transfer_syntaxes,
                    associations=associations,
                    verbose=resolved.verbose,
                )
                per_scp_stats[scp_id].attempted += send_stats.attempted
                per_scp_stats[scp_id].sent += send_stats.sent
                per_scp_stats[scp_id].failed += send_stats.failed
                stats.send_attempted += send_stats.attempted
                stats.sent += send_stats.sent
                stats.send_failed += send_stats.failed
    finally:
        for assoc in associations.values():
            if assoc.is_established:
                assoc.release()

    return stats, per_scp_stats


def main() -> int:
    args = parse_args()
    resolved = resolve_config(args)
    overall_result = 0
    overall_stats = UploadStats()

    for upload_job in resolved.uploads:
        upload_stats, per_scp_stats = process_upload(upload_job, resolved)
        print(
            f"Scanned {upload_job.dicom_folder}: found={upload_stats.files_found} "
            f"filter_matched={upload_stats.filter_matched} ready_to_send={upload_stats.ready_to_send} "
            f"missing_sop_class={upload_stats.missing_sop_class} skipped={upload_stats.skipped} "
            f"unreadable={upload_stats.unreadable}"
        )

        if upload_stats.ready_to_send == 0:
            print(f"No sendable DICOM files found in {upload_job.dicom_folder}; nothing sent.")

        for scp_id, send_stats in per_scp_stats.items():
            scp_server = resolved.scp_servers[scp_id]
            print(
                f"SCP '{scp_server.id}' stats: attempted={send_stats.attempted} "
                f"sent={send_stats.sent} failed={send_stats.failed}"
            )
            if send_stats.attempted > 0 and send_stats.failed == 0:
                print(f"Finished sending files from {upload_job.dicom_folder} to SCP '{scp_server.id}'.")
            if send_stats.failed > 0:
                overall_result = 1

        overall_stats.files_found += upload_stats.files_found
        overall_stats.filter_matched += upload_stats.filter_matched
        overall_stats.ready_to_send += upload_stats.ready_to_send
        overall_stats.missing_sop_class += upload_stats.missing_sop_class
        overall_stats.skipped += upload_stats.skipped
        overall_stats.unreadable += upload_stats.unreadable
        overall_stats.send_attempted += upload_stats.send_attempted
        overall_stats.sent += upload_stats.sent
        overall_stats.send_failed += upload_stats.send_failed

    print(
        "Overall stats: "
        f"files_found={overall_stats.files_found} "
        f"filter_matched={overall_stats.filter_matched} "
        f"ready_to_send={overall_stats.ready_to_send} "
        f"missing_sop_class={overall_stats.missing_sop_class} "
        f"skipped={overall_stats.skipped} "
        f"unreadable={overall_stats.unreadable} "
        f"send_attempted={overall_stats.send_attempted} "
        f"sent={overall_stats.sent} "
        f"send_failed={overall_stats.send_failed}"
    )

    return overall_result


if __name__ == "__main__":
    raise SystemExit(main())
