"""租船维保授权领域服务。

船东在临时租船期间向承租方签发「租船维保授权凭证」，机务据此判断
承租方提交的维保作业是否越权：
- 凭证只授权「小修」类作业，大修（重大维保）始终由船东负责并确认；
- 凭证绑定船舶、承租方与租期起止，租期结束（含提前还船）后承租方
  不得再凭它签发新的维保作业；
- 已经签发的维保作业在记录里留存当时的签发人与授权范围快照，
  凭证后续终止/撤销不影响已批准作业。
"""
from __future__ import annotations

from datetime import date
from typing import Any

from app.services.base import BaseModuleService
from app.store import store


def _parse_day(value: Any) -> date | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


class CharterAuthService(BaseModuleService):
    MODULE = "charter_auth"
    ENTITY = "租船维保授权凭证"
    OPERATION_TERM = "签发授权"
    LIST_FIELDS = [
        "凭证编号", "vessel_id", "船名", "承租方", "租期开始", "租期结束",
        "授权作业类别", "签发人", "签发时间", "交船状态", "登记编号",
        "负责人", "生效版本", "备注说明",
    ]
    REQUIRED_FIELDS = [
        "凭证编号", "vessel_id", "承租方", "租期开始", "租期结束", "授权作业类别",
    ]
    REF_FIELDS = ["vessel_id"]
    STATUS_ORDER = ["草稿", "生效中", "已终止", "已撤销"]
    ACTION_RULES = {
        "签发授权": "生效中",
        "提前还船": "已终止",
        "撤销授权": "已撤销",
    }
    NEGATIVE_ACTIONS = []

    def run_action(
        self,
        entry_id: int,
        action: str,
        context: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        if entry["status"] in ("已终止", "已撤销"):
            return None, (
                f"凭证{entry.get('凭证编号')}已{entry['status']}，"
                "不能再执行「%s」" % action
            )
        if action == "提前还船":
            entry["交船状态"] = "提前还船"
        entry["status"] = target
        entry["pending"] = target == "草稿"
        entry["abnormal"] = False
        return entry, f"{self.ENTITY}已{action}"

    # ── 授权校验辅助：供船舶维保服务调用 ──

    def active_credentials(self, vessel_id: int) -> list[dict[str, Any]]:
        """某船当前仍在租期内、可用于签发维保作业的凭证。"""
        today = date.today()
        result: list[dict[str, Any]] = []
        for row in store.rows(self.MODULE):
            if row.get("vessel_id") != vessel_id:
                continue
            start = _parse_day(row.get("租期开始"))
            end = _parse_day(row.get("租期结束"))
            if row.get("status") != "生效中":
                continue
            if start and today < start:
                continue
            if end and today > end:
                continue
            result.append(row)
        return result

    def authorize_maintenance(
        self,
        auth_id: Any,
        vessel_id: int,
        work_kind: str,
        apply_day: date | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        """校验承租方能否凭凭证签发某类维保作业。

        返回 (凭证, 通过原因)；校验不通过时凭证为 None，原因用于拦截留痕。
        """
        if auth_id in (None, "", 0):
            return None, "缺少租船维保授权凭证，承租方无权自行签发维保作业"
        try:
            auth_id_int = int(auth_id)
        except (ValueError, TypeError):
            return None, f"租船维保授权凭证编号「{auth_id}」无法识别"

        credential = store.find(self.MODULE, auth_id_int)
        if credential is None:
            return None, f"租船维保授权凭证 {auth_id_int} 不存在或已归档"
        if int(credential.get("vessel_id", 0)) != int(vessel_id):
            return None, (
                f"凭证{credential.get('凭证编号')}不属于本船，"
                "不能用于签发本船维保作业"
            )
        if credential.get("status") != "生效中":
            return None, (
                f"凭证{credential.get('凭证编号')}状态为{credential.get('status')}，"
                "租期已结束，承租方不能再签发新的维保作业"
            )

        today = apply_day or date.today()
        start = _parse_day(credential.get("租期开始"))
        end = _parse_day(credential.get("租期结束"))
        if start and today < start:
            return None, (
                f"当前日期{today.isoformat()}早于凭证租期开始日"
                f"{start.isoformat()}，授权尚未生效"
            )
        if end and today > end:
            return None, (
                f"当前日期{today.isoformat()}已超出凭证租期"
                f"（至{end.isoformat()}止），租期外不能签发新的维保作业"
            )

        scopes = [
            part.strip() for part in str(credential.get("授权作业类别", "")).split(",")
            if part.strip()
        ]
        if work_kind not in scopes:
            return None, (
                f"凭证{credential.get('凭证编号')}授权范围为"
                f"「{'、'.join(scopes)}」，不含{work_kind}，越权申请予以拦截"
            )
        return credential, (
            f"凭证{credential.get('凭证编号')}在租期内且授权{work_kind}，校验通过"
        )
