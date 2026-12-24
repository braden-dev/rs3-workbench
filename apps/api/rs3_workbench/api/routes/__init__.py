"""Core routes: everything that isn't owned by an activity module."""

from typing import Annotated

from fastapi import Depends, Request

from rs3_workbench.services import Services


def _services(request: Request) -> Services:
    return request.app.state.services


ServicesDep = Annotated[Services, Depends(_services)]
