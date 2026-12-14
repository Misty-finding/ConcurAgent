"""仅从装配边界接入领域，不让通用工具层依赖 JVM。"""

from concuragent.domains.concurrency import plugin
from concuragent.domains.concurrency.business import project

experiments = plugin
business = project
