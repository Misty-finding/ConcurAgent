"""仅从装配边界接入领域，不让通用工具层依赖 JVM。"""

from concuragent.domains.concurrency import plugin
from concuragent.domains.concurrency.business import project
from concuragent.domains.concurrency.study import catalog

study_page = catalog.query
experiments = plugin
business = project
