"""Base for models that are only ever sent, never received."""

from pydantic import BaseModel, ConfigDict


class View(BaseModel):
    """Defaults are always present in a response, so the published schema marks them required
    and clients don't have to handle fields that can't be missing."""

    model_config = ConfigDict(json_schema_serialization_defaults_required=True)
