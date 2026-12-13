"""项目只选择受管服务，不接受任意连接地址或命令。"""

import hashlib
import tomllib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Service = Literal["mysql", "redis", "rabbitmq"]


class Project(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    project: str = Field(pattern=r"^[a-z][a-z0-9-]{0,23}$")
    lab: Literal["concuragent-lab"]
    services: tuple[Service, ...] = Field(min_length=1, max_length=3)

    @field_validator("services")
    @classmethod
    def unique(cls, items: tuple[Service, ...]) -> tuple[Service, ...]:
        if len(set(items)) != len(items):
            raise ValueError("duplicate service")
        return items

    @classmethod
    def load(cls, path: Path) -> "Project":
        return cls.model_validate(tomllib.loads(path.read_text(encoding="utf-8-sig")))

    def namespace(self, run: str, trial: str) -> str:
        if not run or not trial:
            raise ValueError("missing trial identity")
        identity = repr((self.lab, self.project, run, trial))
        return "ca" + hashlib.sha256(identity.encode()).hexdigest()[:24]

    def bindings(self, run: str, trial: str) -> dict[str, str]:
        namespace = self.namespace(run, trial)
        result = {"LAB_NETWORK": self.lab + "_default", "LAB_SCOPE": namespace}
        if "mysql" in self.services:
            result.update(
                MYSQL_PRIMARY="db1:3306", MYSQL_REPLICA="db2:3306", MYSQL_DATABASE=namespace
            )
        if "redis" in self.services:
            result.update(
                REDIS_CLUSTER="redis1:6379,redis2:6379,redis3:6379", REDIS_PREFIX=namespace + ":"
            )
        if "rabbitmq" in self.services:
            result.update(MQ_NODES="mq1:5672,mq2:5672,mq3:5672", MQ_VHOST=namespace)
        return result
