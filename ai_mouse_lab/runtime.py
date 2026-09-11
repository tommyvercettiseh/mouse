from __future__ import annotations

import json
import os
from pathlib import Path
import random
from typing import Any, Mapping, Sequence

from . import __version__
from .continuous_generator import simulate
from .schema import VIRTUAL_HEIGHT, VIRTUAL_WIDTH

API_VERSION = 1
PROVIDER_NAME = "ai_mouse_lab"
PROFILE_ENV = "AI_MOUSE_LAB_PROFILE"
DATA_ENV = "AI_MOUSE_LAB_DATA_DIR"
DEFAULT_PROFILE_NAME = "master_profile.json"


class ProfileNotFoundError(FileNotFoundError):
    """Raised when no personal Mouse Lab profile can be resolved."""


def _expanded_path(value: str | os.PathLike[str]) -> Path:
    return Path(os.path.expanduser(os.path.expandvars(os.fspath(value))))


def profile_candidates() -> tuple[Path, ...]:
    """Return supported profile locations in lookup order."""
    candidates: list[Path] = []
    explicit = os.environ.get(PROFILE_ENV)
    if explicit:
        candidates.append(_expanded_path(explicit))

    data_dir = os.environ.get(DATA_ENV)
    if data_dir:
        candidates.append(_expanded_path(data_dir) / "profiles" / DEFAULT_PROFILE_NAME)

    for variable in ("LOCALAPPDATA", "APPDATA"):
        base = os.environ.get(variable)
        if base:
            candidates.append(_expanded_path(base) / "AI Mouse Lab" / "profiles" / DEFAULT_PROFILE_NAME)

    # Backwards-compatible source checkout location used by the current desktop app.
    candidates.append(Path(__file__).resolve().parents[1] / "data" / "profiles" / DEFAULT_PROFILE_NAME)

    unique: list[Path] = []
    for candidate in candidates:
        if candidate not in unique:
            unique.append(candidate)
    return tuple(unique)


def resolve_profile_path(profile_path: str | os.PathLike[str] | None = None) -> Path:
    """Resolve an explicit profile or the first available standard profile."""
    if profile_path is not None:
        candidate = _expanded_path(profile_path)
        if candidate.is_dir():
            candidate = candidate / DEFAULT_PROFILE_NAME
        if candidate.is_file():
            return candidate
        raise ProfileNotFoundError(f"AI Mouse profile not found: {candidate}")

    for candidate in profile_candidates():
        if candidate.is_file():
            return candidate
    searched = "\n".join(f"  {path}" for path in profile_candidates())
    raise ProfileNotFoundError(
        "No AI Mouse profile found. Set AI_MOUSE_LAB_PROFILE or pass profile_path.\n"
        f"Searched:\n{searched}"
    )


def load_profile(profile_path: str | os.PathLike[str] | None = None) -> tuple[dict[str, Any], Path]:
    path = resolve_profile_path(profile_path)
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"AI Mouse profile is not valid JSON: {path}") from exc
    if not isinstance(value, dict) or not value:
        raise ValueError(f"AI Mouse profile must be a non-empty JSON object: {path}")
    return value, path


def _point(value: Sequence[float], name: str) -> tuple[float, float]:
    if isinstance(value, (str, bytes)) or len(value) < 2:
        raise ValueError(f"{name} must contain x and y")
    return float(value[0]), float(value[1])


def _target_circle(
    target: Mapping[str, Any] | Sequence[float],
    target_radius: float | None,
    padding_px: float,
    random_generator: random.Random,
) -> tuple[float, float, float, dict[str, float]]:
    padding = max(0.0, float(padding_px))
    bounds: dict[str, float]

    if isinstance(target, Mapping):
        if all(key in target for key in ("left", "top", "right", "bottom")):
            left = float(target["left"])
            top = float(target["top"])
            right = float(target["right"])
            bottom = float(target["bottom"])
            if right <= left or bottom <= top:
                raise ValueError("target bounds must have positive width and height")
            bounds = {"left": left, "top": top, "right": right, "bottom": bottom}
            safe_left = left + padding
            safe_top = top + padding
            safe_right = right - padding
            safe_bottom = bottom - padding
            safe_width = safe_right - safe_left
            safe_height = safe_bottom - safe_top
            if safe_width <= 0 or safe_height <= 0:
                raise ValueError("padding_px leaves no clickable target area")

            shortest_side = min(safe_width, safe_height)
            radius = shortest_side * random_generator.uniform(0.18, 0.28)
            radius = max(min(shortest_side / 2.0, radius), min(1.0, shortest_side / 2.0))
            x_space = max(0.0, safe_width - radius * 2.0)
            y_space = max(0.0, safe_height - radius * 2.0)
            x = safe_left + radius + x_space * random_generator.betavariate(2.2, 2.2)
            y = safe_top + radius + y_space * random_generator.betavariate(2.2, 2.2)
            return x, y, radius, bounds
        elif "x" in target and "y" in target:
            x = float(target["x"])
            y = float(target["y"])
            raw_radius = float(target.get("radius", target_radius or 0.0))
            bounds = {
                "left": x - raw_radius,
                "top": y - raw_radius,
                "right": x + raw_radius,
                "bottom": y + raw_radius,
            }
        else:
            raise ValueError("target must contain x/y or left/top/right/bottom")
    else:
        x, y = _point(target, "target")
        if len(target) >= 3:
            raw_radius = float(target[2])
        elif target_radius is not None:
            raw_radius = float(target_radius)
        else:
            raise ValueError("target_radius is required for an x/y target")
        bounds = {
            "left": x - raw_radius,
            "top": y - raw_radius,
            "right": x + raw_radius,
            "bottom": y + raw_radius,
        }

    radius = raw_radius - padding
    if radius <= 0:
        raise ValueError("padding_px leaves no clickable target area")
    return x, y, radius, bounds


def _event_timeline(
    trial: Mapping[str, Any],
    *,
    scale_x: float,
    scale_y: float,
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = [
        {
            "type": "move",
            "t_ms": float(point["t_ms"]),
            "x": float(point["x"]) / scale_x,
            "y": float(point["y"]) / scale_y,
        }
        for point in trial["points"]
    ]

    clicks = list(trial.get("miss_clicks", [])) + [trial["click"]]
    for click in clicks:
        common = {
            "x": float(click["x"]) / scale_x,
            "y": float(click["y"]) / scale_y,
            "button": "left",
        }
        events.append({"type": "button_down", "t_ms": float(click["down_t_ms"]), **common})
        events.append({"type": "button_up", "t_ms": float(click["up_t_ms"]), **common})

    priority = {"move": 0, "button_down": 1, "button_up": 2}
    events.sort(key=lambda event: (event["t_ms"], priority[event["type"]]))
    return events


QUALITY_TARGET = 9.0
QUALITY_ATTEMPTS = 8


def _quality_report(trial: Mapping[str, Any]) -> dict[str, Any]:
    """Score one generated route for obvious runtime degeneracy.

    This is deliberately a broad guard rail, not a claim that a route is
    indistinguishable from a human. It rejects trajectories that are too
    straight, physically implausible, miss the target, or have odd click timing.
    """
    derived = trial.get("derived", {})
    if not isinstance(derived, Mapping):
        return {
            "score": 0.0,
            "passed": False,
            "reasons": ["missing derived metrics"],
        }

    score = 10.0
    reasons: list[str] = []

    def penalty(amount: float, reason: str) -> None:
        nonlocal score
        score -= amount
        reasons.append(reason)

    efficiency = float(derived.get("path_efficiency", 0.0) or 0.0)
    reaction_ms = float(derived.get("reaction_ms", 0.0) or 0.0)
    movement_ms = float(derived.get("movement_time_ms", 0.0) or 0.0)
    click_delay_ms = float(derived.get("click_delay_ms", 0.0) or 0.0)
    hold_ms = float(derived.get("hold_ms", 0.0) or 0.0)
    peak_speed = float(derived.get("peak_speed_px_s", 0.0) or 0.0)
    click_error = float(derived.get("click_error_px", 0.0) or 0.0)
    radius = max(1.0, float(trial.get("target", {}).get("radius", 1.0) or 1.0))
    correction_count = int(derived.get("correction_count", 0) or 0)
    route_points = len(trial.get("points", []))

    if efficiency <= 0.0:
        penalty(4.0, "invalid path efficiency")
    elif efficiency < 0.68:
        penalty(1.4, "route is excessively indirect")
    elif efficiency < 0.76:
        penalty(0.6, "route is unusually indirect")
    elif efficiency > 0.9985:
        penalty(1.2, "route is almost perfectly straight")
    elif efficiency > 0.995:
        penalty(0.45, "route is very straight")

    if reaction_ms < 55.0:
        penalty(1.2, "reaction time below runtime floor")
    elif reaction_ms > 900.0:
        penalty(0.4, "reaction time unusually long")

    if movement_ms < 120.0:
        penalty(0.9, "movement completes unusually quickly")
    elif movement_ms > 3200.0:
        penalty(0.5, "movement takes unusually long")

    if click_delay_ms < 20.0:
        penalty(0.5, "click follows target entry too quickly")
    elif click_delay_ms > 420.0:
        penalty(0.5, "click delay after target entry is unusually long")

    if hold_ms < 18.0 or hold_ms > 260.0:
        penalty(0.45, "mouse hold duration is outside the broad runtime band")

    if peak_speed > 11500.0:
        penalty(1.6, "measured peak speed exceeds runtime cap")

    if click_error > radius:
        penalty(2.2, "final click lands outside target radius")

    if correction_count > 3:
        penalty(0.45, "too many target-entry corrections")

    if route_points < 12:
        penalty(0.8, "route has too few generated points")

    score = round(max(0.0, min(10.0, score)), 2)
    return {
        "score": score,
        "target": QUALITY_TARGET,
        "passed": score >= QUALITY_TARGET,
        "reasons": reasons,
        "metrics": {
            "path_efficiency": round(efficiency, 4),
            "reaction_ms": round(reaction_ms, 3),
            "movement_time_ms": round(movement_ms, 3),
            "click_delay_ms": round(click_delay_ms, 3),
            "hold_ms": round(hold_ms, 3),
            "peak_speed_px_s": round(peak_speed, 3),
            "click_error_px": round(click_error, 3),
            "target_radius_px": round(radius, 3),
            "correction_count": correction_count,
            "route_points": route_points,
        },
    }


def create_plan(
    start: Sequence[float],
    target: Mapping[str, Any] | Sequence[float],
    *,
    target_radius: float | None = None,
    padding_px: float = 0.0,
    profile_path: str | os.PathLike[str] | None = None,
    profile: Mapping[str, Any] | None = None,
    seed: int | None = None,
    coordinate_size: Sequence[float] = (VIRTUAL_WIDTH, VIRTUAL_HEIGHT),
) -> dict[str, Any]:
    """Create a complete executable mouse timeline for one target.

    Normal runtime calls use a small quality gate: several independent
    candidates may be generated and the first route scoring >= 9/10 is used.
    Explicit seeds remain deterministic and are scored without retrying.
    """
    if profile is not None and profile_path is not None:
        raise ValueError("pass profile or profile_path, not both")
    if profile is None:
        loaded_profile, resolved_path = load_profile(profile_path)
        profile_source: str | None = str(resolved_path)
    else:
        loaded_profile = dict(profile)
        if not loaded_profile:
            raise ValueError("profile must be a non-empty mapping")
        profile_source = None

    width, height = _point(coordinate_size, "coordinate_size")
    if width <= 0 or height <= 0:
        raise ValueError("coordinate_size must have positive width and height")
    scale_x = VIRTUAL_WIDTH / width
    scale_y = VIRTUAL_HEIGHT / height
    start_x, start_y = _point(start, "start")

    def build_candidate(candidate_seed: int) -> tuple[dict[str, Any], dict[str, float]]:
        target_generator = random.Random(candidate_seed ^ 0x7A26E91D)
        target_x, target_y, radius, bounds = _target_circle(
            target,
            target_radius,
            padding_px,
            target_generator,
        )
        generator_plan = {
            "schema_version": 3,
            "seed": candidate_seed,
            "targets": [
                {
                    "index": 0,
                    "start": [start_x * scale_x, start_y * scale_y],
                    "target": [target_x * scale_x, target_y * scale_y],
                    "radius": radius * min(scale_x, scale_y),
                }
            ],
        }
        trial = simulate(generator_plan, loaded_profile, seed=candidate_seed)[0]
        return trial, bounds

    attempts = 1 if seed is not None else QUALITY_ATTEMPTS
    best: tuple[float, int, dict[str, Any], dict[str, float], dict[str, Any]] | None = None

    for attempt in range(1, attempts + 1):
        candidate_seed = (
            int(seed)
            if seed is not None
            else int.from_bytes(os.urandom(8), "big")
        )
        trial, bounds = build_candidate(candidate_seed)
        quality = _quality_report(trial)
        quality["attempt"] = attempt

        score = float(quality["score"])
        candidate = (score, candidate_seed, trial, bounds, quality)
        if best is None or score > best[0]:
            best = candidate

        if bool(quality["passed"]):
            break

    if best is None:
        raise RuntimeError("mouse quality gate produced no candidate")

    _score, actual_seed, trial, bounds, quality = best
    quality["attempts_used"] = int(quality.get("attempt", 1))
    quality["max_attempts"] = attempts

    events = _event_timeline(trial, scale_x=scale_x, scale_y=scale_y)

    return {
        "api_version": API_VERSION,
        "provider": PROVIDER_NAME,
        "provider_version": __version__,
        "seed": actual_seed,
        "profile_path": profile_source,
        "target_bounds": bounds,
        "padding_px": max(0.0, float(padding_px)),
        "coordinate_size": {"width": width, "height": height},
        "model_coordinate_size": {"width": VIRTUAL_WIDTH, "height": VIRTUAL_HEIGHT},
        "events": events,
        "duration_ms": max(float(event["t_ms"]) for event in events),
        "quality": quality,
        "trial": trial,
    }


def manifest() -> dict[str, Any]:
    return {
        "api_version": API_VERSION,
        "name": PROVIDER_NAME,
        "version": __version__,
        "capabilities": [
            "timed_move_points",
            "reaction_delay",
            "click_delay",
            "click_hold",
            "target_padding",
            "overshoot",
            "corrections",
            "miss_recovery",
            "quality_gate",
            "quality_telemetry",
        ],
    }


class MouseProvider:
    api_version = API_VERSION
    name = PROVIDER_NAME
    version = __version__

    def manifest(self) -> dict[str, Any]:
        return manifest()

    def create_plan(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return create_plan(*args, **kwargs)


def get_provider() -> MouseProvider:
    return MouseProvider()


__all__ = [
    "API_VERSION",
    "MouseProvider",
    "ProfileNotFoundError",
    "create_plan",
    "get_provider",
    "load_profile",
    "manifest",
    "profile_candidates",
    "resolve_profile_path",
]
