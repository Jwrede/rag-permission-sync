"""Effective view permission of a BookStack page per role, computed from the content-permissions API.

Mirrors BookStack's EntityPermissionEvaluator / JointPermissionBuilder (v26.12):
walk page -> chapter -> book; the first role-specific entry for the role wins; the first
non-inheriting "everyone else" fallback is used if no role entry was found up to and including
that level; without either, the role-level permission "page-view-all" decides. The admin role
sees everything. Not covered: "page-view-own" for page owners (the seed makes the admin user
own all content).
"""

from __future__ import annotations


def chain_keys(page: dict) -> list[str]:
    keys = [f"page:{page['id']}"]
    if page.get("chapter_id"):
        keys.append(f"chapter:{page['chapter_id']}")
    keys.append(f"book:{page['book_id']}")
    return keys


def role_can_view(role_id: int, chain: list[dict], view_all: bool) -> bool:
    role_val = fallback = None
    for perms in chain:
        if role_val is None:
            for rp in perms.get("role_permissions", []):
                if rp["role_id"] == role_id:
                    role_val = bool(rp["view"])
                    break
        fb = perms.get("fallback_permissions") or {}
        if fallback is None and fb and not fb.get("inheriting", True):
            fallback = bool(fb.get("view"))
        if fallback is not None:
            break
    if role_val is not None:
        return role_val
    if fallback is not None:
        return fallback
    return view_all


def allowed_roles(page: dict, perms_by_key: dict[str, dict], roles: dict[int, dict]) -> list[int]:
    """roles: role_id -> {"admin": bool, "view_all": bool}. Returns sorted role ids that may view."""
    chain = [perms_by_key.get(k, {}) for k in chain_keys(page)]
    return sorted(rid for rid, r in roles.items() if r["admin"] or role_can_view(rid, chain, r["view_all"]))
