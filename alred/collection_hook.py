"""Optional published Fabric context adapter for standalone CLI health collection."""

from pathlib import Path
import sys
import os
import stat

from .collection_catalog import CatalogError, sha
from .project import ProjectError, load_text
from .project_collections import ProjectCollections, parse_manifest
from .config_storage import read as read_policy
from .runtime_locks import LockError
from .config_body import ConfigBodyError

EXPECTED = (CatalogError, ProjectError, LockError, ConfigBodyError, OSError)


def warn(exc):
    print(
        f"{getattr(exc, 'code', 'COLLECTION_INDEX_STORAGE')}: 共通保存への登録を確認してください。{exc}",
        file=sys.stderr,
    )


def read_local(path, maximum):
    if any(p.is_symlink() for p in (path, *path.parents)):
        raise CatalogError(
            "COLLECTION_INDEX_IDENTITY", "参照先に symlink は使用できません。"
        )
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_size > maximum
        ):
            raise CatalogError(
                "COLLECTION_INDEX_IDENTITY",
                "参照先の形式・所有者・サイズを確認してください。",
            )
        data = stream.read(maximum + 1)
        final = os.fstat(stream.fileno())
        if len(data) > maximum or (
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
        ) != (final.st_size, final.st_mtime_ns, final.st_ctime_ns):
            raise CatalogError(
                "COLLECTION_INDEX_IDENTITY", "読み込み中に参照先が変更されました。"
            )
        return data


def capture(args):
    if not getattr(args, "collect", False) or getattr(
        args, "_catalog_registration_managed", False
    ):
        return None
    directory = Path.cwd()
    context_path = directory / "context.yaml"
    if not context_path.exists():
        return None
    try:
        if (
            any(p.is_symlink() for p in (context_path, *context_path.parents))
            or context_path.stat().st_size > 65536
        ):
            raise CatalogError(
                "COLLECTION_INDEX_IDENTITY", "Fabric context の形式を確認してください。"
            )
        context_raw = read_local(context_path, 65536)
        context = load_text(context_raw.decode("utf-8"))
        if not isinstance(context, dict) or context.get("project_root") != "../..":
            raise CatalogError(
                "COLLECTION_INDEX_IDENTITY", "公開された Fabric context が必要です。"
            )
        service = ProjectCollections(directory.parent.parent)
        fid = context.get("fabric_id")
        if directory.parent.name != "fabrics" or fid != directory.name:
            raise CatalogError(
                "COLLECTION_INDEX_IDENTITY", "Fabric ディレクトリが一致しません。"
            )
        outputs = service.project.outputs(
            service.state["plan"], service.state["project"], None
        )
        expected_context = outputs.get(f"fabrics/{fid}/context.yaml", "").encode()
        expected_hosts = outputs.get(f"fabrics/{fid}/hosts.yaml", "").encode()
        hosts_path = Path(args.hosts).absolute()
        if (
            expected_context != context_raw
            or hosts_path != directory / "hosts.yaml"
            or hosts_path.is_symlink()
            or read_local(hosts_path, 16 * 1024**2) != expected_hosts
        ):
            raise CatalogError(
                "COLLECTION_INDEX_IDENTITY",
                "公開 context／hosts と収集入力が一致しません。",
            )
        policy = read_policy(service.project.root)
        lab_binding = None
        if service.state.get('lab') and getattr(args, 'purpose', None) == 'inspection':
            from .lab_runtime_bindings import checked
            lab_binding = checked(service.project)[0]['id']
            args._lab_runtime_binding_id = lab_binding
        return dict(
            lab_binding=lab_binding,
            directory=str(directory),
            project=str(service.project.root),
            revision=service.state["current"],
            context_hash=sha(context_raw),
            hosts_hash=sha(expected_hosts),
            policy=policy,
            store_id=context["operation_store_id"],
            fabric_id=fid,
        )
    except (*EXPECTED, UnicodeError) as exc:
        warn(exc)
        return None


def publish(captured, workspace, phase):
    if captured is None:
        return None
    try:
        directory = Path(captured["directory"])
        service = ProjectCollections(captured["project"])
        if (
            service.state["current"] != captured["revision"]
            or sha(read_local(directory / "context.yaml", 65536))
            != captured["context_hash"]
            or sha(read_local(directory / "hosts.yaml", 16 * 1024**2))
            != captured["hosts_hash"]
            or read_policy(service.project.root) != captured["policy"]
        ):
            raise CatalogError(
                "COLLECTION_INDEX_IDENTITY",
                "収集中に公開台帳・保存設定が変更されました。原本を保持しています。",
            )
        root = workspace.operation_root.absolute()
        manifest_path = root / "health" / phase / "collection-manifest.yaml"
        if manifest_path.is_symlink() or manifest_path.stat().st_size > 16 * 1024**2:
            raise CatalogError(
                "COLLECTION_INDEX_INVALID", "公開 Manifest を確認してください。"
            )
        manifest = parse_manifest(read_local(manifest_path, 16 * 1024**2))
        targets = list(manifest["spec"]["hosts"])
        if any(
            captured["fabric_id"]
            not in service.rows.get(host, {}).get("fabric_ids", [])
            for host in targets
        ):
            raise CatalogError(
                "COLLECTION_INDEX_IDENTITY", "収集対象が公開 Fabric と一致しません。"
            )
        # Manifest paths are emitted by CLI relative to its CWD or as absolute paths.
        # Resolve them explicitly before passing the operation-bounded adapter.
        for host in manifest["spec"]["hosts"].values():
            for command in host["commands"].values():
                if command.get("file"):
                    command["file"] = str(Path(command["file"]).absolute())
        from .collection_publication import publish as publish_collection

        result = publish_collection(
            service,
            manifest,
            raw_root=root,
            source_store_id=captured["store_id"],
            target_hosts=targets,
            policy=captured["policy"],
        )
        if phase == 'before' and captured.get('lab_binding'):
            from .lab_comparison import pin
            ident = pin(service.project, captured['lab_binding'], captured['revision'],
                        [dict(manifest=manifest,source_store_id=captured['store_id'])])
            print('Lab inspection ID ' + ident, file=sys.stderr)
        for warning in result["warnings"]:
            warn(CatalogError(warning["code"], warning["message"]))
        return result
    except (*EXPECTED, UnicodeError) as exc:
        warn(exc)
        return None
