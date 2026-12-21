from typing import Dict, Optional

from clipped.compact.pydantic import Field, StrictInt, StrictStr
from polyaxon._schemas.base import BaseSchemaModel


class ThrottleConfig(BaseSchemaModel):
    rates: Optional[Dict[StrictStr, StrictInt]] = None
    num_proxies: Optional[StrictInt] = Field(alias="numProxies", default=None, ge=1)
