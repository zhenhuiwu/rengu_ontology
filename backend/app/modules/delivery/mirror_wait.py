"""Wait for committed target mirror data, without dispatching a new sync or reading source rows."""

from app.common.auth import check_func
from app.core.errors import AppError
from app.modules.delivery.application_assets import FORMAT
from app.modules.delivery.object_bindings import reused_binding_status, stamp


def mirror_keys(manifest, receipts):
    if manifest.get("format") != FORMAT:
        return set()
    return {key for key, receipt in receipts.items()
            if manifest["nodes"][key]["target"] == "object" and (receipt.get("dataBinding") or {}).get("mode") == "mirror"}


async def wait_for_mirrors(session, user, row, key):
    nodes = row.manifest["nodes"]
    mirrors = mirror_keys(row.manifest, row.receipts)
    if not mirrors:
        return None, {}
    if key is not None:
        needed, pending = set(), list(nodes[key].get("dependsOn", []))
        while pending:
            dep = pending.pop()
            if dep not in needed:
                needed.add(dep)
                pending.extend(nodes[dep].get("dependsOn", []))
        mirrors.intersection_update(needed)
    ready = {}
    if mirrors:
        check_func(user, "object-types", "manage")
    for dep in sorted(mirrors):
        receipt = row.receipts[dep]
        code = receipt["targetId"]
        original_run = receipt["dataBinding"].get("runId")
        info = {"key": dep, "targetId": code, "runId": original_run, "label": receipt.get("name") or code}
        baseline = receipt.get("dataBindingDigest")
        if baseline and await stamp(session, user, code) != baseline:
            raise AppError(f"对象 {code} 的目标读取绑定已变化，请核对原安装回执后重新预检",
                           code="PACKAGE_COMPLETED_TARGET_CHANGED", status_code=409, details={**info, "status":"changed"})
        live = await reused_binding_status(session, user, code)
        status = live["status"]
        info.update(status=status, runId=live.get("runId") or original_run, processed=live.get("processed", 0))
        if live["mode"] == "mirror" and status == "succeeded" and live.get("complete"):
            ready[dep] = {k: live[k] for k in ("status", "complete", "processed", "runId") if k in live}
            continue
        if live["mode"] == "mirror" and status in {"queued", "running", "validating", "paused"}:
            return info, ready
        reason = {"failed": "同步失败", "cancelled": "同步已取消", "restartRequired": "源结构需重新核对",
                  "interrupted": "同步运行已中断", "needsSync": "尚无对应镜像",
                  "succeeded": "同步未形成完整基线"}.get(status, "读取绑定或镜像状态已变化")
        run = f"（运行 {info['runId']}）" if info["runId"] else ""
        raise AppError(f"对象 {code} 的{reason}{run}。请在数据连接中核对该对象的同步，恢复后继续原迁移。",
                       code="PACKAGE_MIRROR_INCOMPLETE", status_code=409, details=info)
    return None, ready
