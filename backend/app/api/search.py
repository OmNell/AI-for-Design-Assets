"""双模式检索、点击及管理员向量索引入口。"""
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request, Response

from app.api.action_tracking import ActionRoute, track
from app.api.dependencies import client_host, feature_access, require_login_context
from app.schemas.search import BuildIndex, ClickRequest, IndexStatus, SearchPage, SearchRequest, SearchResult, SearchSuggestions, SuggestionQuery
from app.services.auth.service import LoginContext

router = APIRouter(prefix="/api", route_class=ActionRoute)
Login = Annotated[LoginContext, Depends(require_login_context)]


@router.post("/search", response_model=SearchResult)
def search(body: SearchRequest, request: Request, login: Login) -> SearchResult:
    return request.app.state.search.search(body, login, client_host(request))


@router.post("/search/page", response_model=SearchResult)
def page(body: SearchPage, request: Request, login: Login) -> SearchResult:
    return request.app.state.search.page(body, login, client_host(request))


@router.post("/search/suggestions", response_model=SearchSuggestions)
def suggestions(body: SuggestionQuery, request: Request, response: Response, login: Login) -> SearchSuggestions:
    response.headers["Cache-Control"] = "private, no-store"
    return request.app.state.search.suggestions(login, body.field, body.q.strip())


@router.post("/search/click", status_code=204)
def click(body: ClickRequest, request: Request, login: Login) -> Response:
    feature_access(request, business=True)
    request.app.state.search.click(body, login, client_host(request))
    return Response(status_code=204)


@router.get("/admin/vector-indexes", response_model=IndexStatus)
def indexes(request: Request, login: Login) -> IndexStatus:
    return request.app.state.indexes.read(login)


@router.post("/admin/vector-indexes", response_model=IndexStatus, status_code=202,
             dependencies=[track("建立向量索引", "vector_index")])
def build(body: BuildIndex, request: Request, login: Login) -> IndexStatus:
    return request.app.state.indexes.create(body, login, client_host(request))


@router.post("/admin/vector-indexes/{generation}/{action}", response_model=IndexStatus,
             dependencies=[track("管理索引版本", "vector_index", "generation")])
def index_action(generation: int, action: Literal["retry", "switch", "rollback", "cancel"],
                 request: Request, login: Login, product_id: Annotated[int | None, Query(gt=0)] = None) -> IndexStatus:
    return request.app.state.indexes.action(generation, action, login, client_host(request), product_id=product_id)
