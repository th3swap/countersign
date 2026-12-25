"""Read opportunities through the Partner Central Selling API. Read only."""

from __future__ import annotations

from typing import Any, Iterator, Protocol


class Records(Protocol):
    def get(self, opportunity: str) -> dict[str, Any]: ...
    def all(self) -> Iterator[dict[str, Any]]: ...


class SellingApi:
    """GetOpportunity and ListOpportunities. Every write goes through the agent and the gate instead."""

    def __init__(self, catalog: str = "Sandbox", *, profile: str | None = None, client: Any = None) -> None:
        self.catalog = catalog
        if client is None:
            import boto3

            client = boto3.Session(profile_name=profile, region_name="us-east-1").client("partnercentral-selling")
        self.client = client

    def get(self, opportunity: str) -> dict[str, Any]:
        reply = self.client.get_opportunity(Catalog=self.catalog, Identifier=opportunity)
        reply.pop("ResponseMetadata", None)
        return reply

    def all(self) -> Iterator[dict[str, Any]]:
        token = None
        while True:
            extra = {"NextToken": token} if token else {}
            page = self.client.list_opportunities(Catalog=self.catalog, MaxResults=50, **extra)
            for row in page.get("OpportunitySummaries", []):
                yield self.get(row["Id"])
            token = page.get("NextToken")
            if not token:
                return
