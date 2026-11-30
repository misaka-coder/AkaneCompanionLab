"""Project QQ file receipts; never decide whether a transport may be retried."""
from __future__ import annotations

import logging

from .outcomes import successful_send_count

logger = logging.getLogger(__name__)


def _status(receipt):
    status = str(receipt.get("status") or "").lower()
    if status in {"unknown", "execution_unknown"}:
        return "unknown"
    if status in {"queued", "pending", "processing", "partial", "failed"}:
        return status
    return "sent" if successful_send_count(receipt) else "unknown" if receipt.get("ok") else "failed"


def _facts(receipt):
    leaves = {mode: _status(receipt[mode + "_result"]) for mode in ("file", "voice")
              if isinstance(receipt.get(mode + "_result"), dict)}
    if not leaves:
        leaves = {"voice" if receipt.get("delivery_mode") == "voice" else "file": _status(receipt)}
    return _status(receipt), leaves


def _service(engine):
    # File material support is optional on channel-only runtimes.
    getter = getattr(engine, "_get_generated_file_service", None)
    return getter() if getter else None


def project_qq_file_receipts(*, engine, context, results):
    """Replay only the bounded projection from original receipts, without sending."""
    errors = []
    for receipt in results:
        marker = receipt.get("material_projection") or {}
        if not isinstance(marker, dict) or not marker.get("token"):
            continue  # Historical receipts have no reliable observation identity.
        try:
            service = _service(engine)
            status, leaves = _facts(receipt)
            saved = service is not None and service.project_delivery_receipt(
                profile_user_id=context.profile_user_id, session_id=context.session_id,
                generated_id=marker["generated_id"], token=marker["token"], status=status, leaves=leaves)
            if not saved:
                raise ValueError("material_projection_unavailable")
        except Exception as exc:
            reason = "material_projection_" + type(exc).__name__
            receipt["material_projection_error"] = reason
            errors.append(reason)
            logger.warning("QQ material display projection failed: %s", reason)
        else:
            receipt.pop("material_projection_error", None)
    return errors


class QQMaterialDeliveryObserver:
    """A batch-local observer of decisions owned by QQMessageDelivery."""
    def __init__(self, *, engine, context):
        self.engine = engine
        self.context = context
        self.errors = []

    def begin(self, target, *, delivery_mode):
        generated_id = str(target.get("generated_id") or "")
        if not generated_id:
            return {}
        try:
            service = _service(self.engine)
            token = service.begin_delivery_projection(profile_user_id=self.context.profile_user_id,
                session_id=self.context.session_id, generated_id=generated_id, channel="qq", delivery_mode=delivery_mode) if service else ""
            if not token:
                raise ValueError("material_projection_unavailable")
            return {"generated_id": generated_id, "token": token}
        except Exception as exc:
            reason = "material_projection_begin_" + type(exc).__name__
            self.errors.append(reason)
            logger.warning("QQ material display projection failed: %s", reason)
            return {"generated_id": generated_id, "error": reason}

    def finish(self, receipt, *, marker, previous):
        # None means no new attempt. A failed begin must NOT borrow the prior
        # token and relabel a different transport attempt as the older one.
        marker = marker if marker is not None else previous.get("material_projection")
        receipt.pop("material_projection", None)
        if marker:
            receipt["material_projection"] = marker
        self.errors.extend(project_qq_file_receipts(engine=self.engine, context=self.context, results=[receipt]))


def send_qq_files_with_projection(*, engine, qq_gateway, context, events, **send_options):
    """Observe the gateway's actual attempt boundary, without re-selecting targets.

    The gateway alone decides target identity, mode, retryability and whether
    any new attempt starts. Tokens on its original receipts support display
    repair only, never sending or retry authorization.
    """
    observer = QQMaterialDeliveryObserver(engine=engine, context=context)
    if getattr(engine, "_get_generated_file_service", None) is not None:
        send_options["delivery_observer"] = observer
    result = qq_gateway.send_generated_files(context, events, **send_options)
    if observer.errors:
        return {**result, "material_projection_errors": observer.errors}
    return result
