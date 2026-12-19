"""Teacher-facing difficulty options for the shared paper engine."""
from typing import Literal

from fastapi import APIRouter, Request

from backend.app.routers.paper_engine import assemble, router as engine_router
from backend.app.schemas.paper_engine import PaperAssembleResponse, PaperBlueprint

DIFFICULTY_LEVELS = {
    "basic": (0.3, "偏基础"),
    "balanced": (0.5, "适中"),
    "challenge": (0.7, "偏拔高"),
}


class TeacherBlueprint(PaperBlueprint):
    difficulty_level: Literal["basic", "balanced", "challenge"] | None = None


router = APIRouter()
# Replace assembly at the TutorOS boundary while keeping the other engine routes.
router.routes.extend(route for route in engine_router.routes if route.endpoint is not assemble)


@router.post(engine_router.prefix + "/assemble", response_model=PaperAssembleResponse)
async def assemble_for_teacher(blueprint: TeacherBlueprint, request: Request):
    if blueprint.difficulty_level is None:
        return await assemble(blueprint, request)

    target, label = DIFFICULTY_LEVELS[blueprint.difficulty_level]
    result = await assemble(blueprint.model_copy(update={"target_difficulty": target, "difficulty_tolerance": 0.1}), request)
    summary = result.diagnostic.human_summary
    other, separator, _ = summary.partition("实际平均难度 ")
    if separator:
        message = f"本卷整体难度与「{label}」有差距，已保留可用题。"
        result.diagnostic.human_summary = other + message
    return result
