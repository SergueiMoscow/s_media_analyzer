"""Эндпоинты кластеров."""
from fastapi import APIRouter, Depends, Query

from api.deps import get_scope, get_session, require_api_key
from common.exceptions import NotFound
from repositories.faces import get_cluster, get_cluster_faces, list_clusters
from repositories.scope import Scope, cluster_in_scope
from schemas.clusters import (
    ClusterAssignRequest,
    ClusterAssignResult,
    ClusterMergeRequest,
    ClusterOut,
)
from schemas.common import Page
from schemas.faces import FaceOut
from schemas.files import PromoteItem
from services.clustering import (
    assign_cluster_service,
    build_cluster_out,
    build_faces_out,
    merge_clusters_service,
    promotable_files_for_cluster,
    set_ignored_service,
)

router = APIRouter(dependencies=[Depends(require_api_key)])


@router.get('/clusters', response_model=Page[ClusterOut])
async def clusters_list(
    session=Depends(get_session),
    unassigned: bool | None = None,
    ignored: bool | None = None,
    min_size: int | None = None,
    limit: int = Query(default=100, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    scope: Scope = Depends(get_scope),
):
    clusters, total = await list_clusters(
        session,
        unassigned=unassigned,
        ignored=ignored,
        min_size=min_size,
        limit=limit,
        offset=offset,
        scope=scope,
    )
    items = [await build_cluster_out(session, c, scope) for c in clusters]
    return Page(items=items, total=total, limit=limit, offset=offset)


@router.get('/clusters/{cluster_id}/faces', response_model=Page[FaceOut])
async def cluster_faces(
    cluster_id: int,
    session=Depends(get_session),
    limit: int = Query(default=100, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    scope: Scope = Depends(get_scope),
):
    await _cluster_or_404(session, cluster_id, scope)
    faces, total = await get_cluster_faces(
        session, cluster_id, limit=limit, offset=offset, scope=scope
    )
    return Page(
        items=await build_faces_out(session, faces), total=total, limit=limit, offset=offset
    )


@router.get('/clusters/{cluster_id}/promotable-files', response_model=list[PromoteItem])
async def cluster_promotable_files(
    cluster_id: int, session=Depends(get_session), scope: Scope = Depends(get_scope)
):
    await _cluster_or_404(session, cluster_id, scope)
    return await promotable_files_for_cluster(session, cluster_id, scope)


@router.post('/clusters/{cluster_id}/assign', response_model=ClusterAssignResult)
async def cluster_assign(
    cluster_id: int,
    body: ClusterAssignRequest,
    session=Depends(get_session),
    scope: Scope = Depends(get_scope),
):
    return await assign_cluster_service(
        session, cluster_id, body.person_id, body.name, body.promote, scope
    )


@router.post('/clusters/{cluster_id}/merge', response_model=ClusterOut)
async def cluster_merge(
    cluster_id: int,
    body: ClusterMergeRequest,
    session=Depends(get_session),
    scope: Scope = Depends(get_scope),
):
    return await merge_clusters_service(session, cluster_id, body.target_cluster_id, scope)


@router.post('/clusters/{cluster_id}/ignore', response_model=ClusterOut)
async def cluster_ignore(
    cluster_id: int, session=Depends(get_session), scope: Scope = Depends(get_scope)
):
    return await set_ignored_service(session, cluster_id, True, scope)


@router.delete('/clusters/{cluster_id}/ignore', response_model=ClusterOut)
async def cluster_unignore(
    cluster_id: int, session=Depends(get_session), scope: Scope = Depends(get_scope)
):
    return await set_ignored_service(session, cluster_id, False, scope)


async def _cluster_or_404(session, cluster_id: int, scope: Scope):
    if await get_cluster(session, cluster_id) is None or not await cluster_in_scope(
        session, cluster_id, scope
    ):
        raise NotFound(error_code='not_found', error_message='Cluster not found')
