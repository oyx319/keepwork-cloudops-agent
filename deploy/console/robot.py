"""Encrypted PC robot identity. Storing credentials never starts a subscription."""

import os
import re
import secrets

from fastapi import HTTPException

FILE = "dingtalk.json"
FIELDS = {"client_id", "client_secret", "robot_code"}


def validate(data):
    if data == {"removed": True} and data["removed"] is True:
        return
    if not isinstance(data, dict) or set(data) != FIELDS:
        raise ValueError
    for field, value in data.items():
        if field == "robot_code" and value == "":
            continue
        if not isinstance(value, str) or not re.fullmatch(r"[\x21-\x7e]{1,512}", value):
            raise ValueError


class Robot:
    def __init__(self, vault):
        self.vault = vault
        self.revision = secrets.token_hex(16)

    def public(self):
        info = {
            "configured": False,
            "encrypted": False,
            "storage_error": True,
            "revision": self.revision,
        }
        if not self.vault:
            return info
        try:
            data = self.vault.read(FILE)
        except OSError:
            return info
        configured = bool(data and "client_id" in data)
        return {**info, "storage_error": False, "configured": configured, "encrypted": configured}

    def change(self, op, body):
        if not self.vault:
            raise HTTPException(503, "机器人加密存储不可用")
        if body.get("revision") != self.revision:
            raise HTTPException(409, "凭据配置已更新，请刷新")
        item = {k: v for k, v in body.items() if k != "revision"}
        if op == "save" and set(item) == FIELDS:
            try:
                validate(item)
            except ValueError:
                raise HTTPException(400, "请检查机器人凭据格式") from None
        elif op == "remove" and set(item) == {"confirmed"} and item["confirmed"] is True:
            # Never import a removed identity from a stale environment at restart.
            item = {"removed": True}
        else:
            raise HTTPException(400)
        try:
            self.vault.write(FILE, item)
        except OSError:
            raise HTTPException(503, "无法写入机器人加密配置") from None
        self.revision = secrets.token_hex(16)

    def stream_pair(self):
        """Called only after the existing live opt-ins, tenant and role checks."""
        if not self.vault:
            raise ValueError("Stream storage locked")
        data = self.vault.read(FILE)
        if data is None:
            data = {
                "client_id": os.getenv("DING_CLIENT_ID", ""),
                "client_secret": os.getenv("DING_CLIENT_SECRET", ""),
                "robot_code": os.getenv("DING_ROBOT_CODE", ""),
            }
            try:
                validate(data)
            except ValueError:
                raise ValueError("missing Stream identity") from None
            self.vault.write(FILE, data)
        if data.get("removed"):
            raise ValueError("Stream identity removed")
        return data["client_id"], data["client_secret"]
