"""Apply one scenario event to BookStack through its REST API."""

from __future__ import annotations

from .bookstack import BookStack
from .seed import ROLE_PERMS, entity_perms

INHERIT = {"fallback_permissions": {"inheriting": True}, "role_permissions": []}


def apply(bs: BookStack, st: dict, ev: dict) -> None:
    roles = st["roles"]
    k = ev["kind"]
    if k == "book_perms":
        bs.put(f"content-permissions/book/{st['books'][ev['book']]}", entity_perms(ev["allow"], roles))
    elif k in ("page_perms", "chapter_perms"):
        kind = k.split("_")[0]
        eid = st["pages"][ev["page"]] if kind == "page" else st["chapters"][ev["chapter"]]
        body = INHERIT if ev["allow"] is None else entity_perms(ev["allow"], roles)
        bs.put(f"content-permissions/{kind}/{eid}", body)
    elif k == "book_fallback":
        bid = st["books"][ev["book"]]
        cur = bs.get(f"content-permissions/book/{bid}")
        bs.put(f"content-permissions/book/{bid}", {
            "fallback_permissions": {"inheriting": False, "view": ev["view"], "create": False, "update": False,
                                     "delete": False},
            "role_permissions": [{k2: rp[k2] for k2 in ("role_id", "view", "create", "update", "delete")}
                                 for rp in cur["role_permissions"]]})
    elif k == "page_move":
        bs.put(f"pages/{st['pages'][ev['page']]}", {"book_id": st["books"][ev["book"]]})
    elif k == "user_roles":
        bs.put(f"users/{st['users'][ev['user']]['id']}", {"roles": [roles[r] for r in ev["roles"]]})
    elif k == "role_view_all":
        perms = ROLE_PERMS if ev["on"] else [p for p in ROLE_PERMS if p != "page-view-all"]
        bs.put(f"roles/{roles[ev['role']]}", {"permissions": perms})
    elif k == "page_delete":
        bs.delete(f"pages/{st['pages'][ev['page']]}")
    elif k == "page_restore":
        pid = st["pages"][ev["page"]]
        for item in bs.list_all("recycle-bin"):
            if item["deletable_type"] == "page" and item["deletable_id"] == pid:
                bs.put(f"recycle-bin/{item['id']}", {})
                return
        raise RuntimeError(f"page {ev['page']} not in recycle bin")
    elif k == "page_edit":
        pid = st["pages"][ev["page"]]
        md = bs.get(f"pages/{pid}")["markdown"]
        bs.put(f"pages/{pid}", {"markdown": md.rstrip() + "\n\n" + ev["append"] + "\n"})
    else:
        raise ValueError(k)
