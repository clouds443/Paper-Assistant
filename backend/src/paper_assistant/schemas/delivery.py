"""Strict, versioned server-owned delivery recipes."""
from typing import Annotated, Literal

from pydantic import Field

from paper_assistant.schemas.common import Contract


class ReviewRecipe(Contract):
    kind: Literal["review"]
    version: Literal["1"]
    topic: str = Field(min_length=1, max_length=500)


class GraphRecipe(Contract):
    kind: Literal["graph"]
    version: Literal["1"]


class ExportRecipe(Contract):
    kind: Literal["review_export"]
    version: Literal["1"]
    review_id: str = Field(min_length=1, max_length=64)
    review_revision: int = Field(ge=1)
    expected_review_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    formats: list[Literal["html", "pdf", "zip", "bib", "ris"]] = Field(min_length=1, max_length=5)


class DeliveryOptions(Contract):
    delivery_recipe: Annotated[ReviewRecipe | GraphRecipe | ExportRecipe, Field(discriminator="kind")]


class DeliveryRunRequest(Contract):
    task_type: Literal["delivery.review", "delivery.graph", "delivery.review_export"]
    message: str = Field(min_length=1, max_length=8000)
    paper_ids: list[str] = Field(default_factory=list, max_length=100)
    dataset_ids: list[str] = Field(default_factory=list, max_length=20)
    options: DeliveryOptions
