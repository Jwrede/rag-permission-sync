from rag_permsync.acl import allowed_roles, role_can_view

DENY_OTHERS = {"inheriting": False, "view": False}


def perms(roles=(), fallback=None):
    return {"role_permissions": [{"role_id": r, "view": v} for r, v in roles],
            "fallback_permissions": fallback or {"inheriting": True}}


def test_no_entity_permissions_falls_back_to_role_level():
    chain = [perms(), perms()]
    assert role_can_view(5, chain, view_all=True) is True
    assert role_can_view(5, chain, view_all=False) is False


def test_role_entry_on_page_beats_book_fallback():
    chain = [perms(roles=[(5, True)]), perms(fallback=DENY_OTHERS)]
    assert role_can_view(5, chain, view_all=False) is True


def test_fallback_on_page_stops_walk_up():
    # page says "everyone else: no"; the book grants role 5, but BookStack stops at the page level
    chain = [perms(fallback=DENY_OTHERS), perms(roles=[(5, True)])]
    assert role_can_view(5, chain, view_all=True) is False


def test_role_entry_found_below_fallback_level_counts():
    chain = [perms(roles=[(5, False)]), perms(fallback={"inheriting": False, "view": True})]
    assert role_can_view(5, chain, view_all=True) is False


def test_chapter_restriction_applies_to_pages_without_own_entries():
    page = {"id": 1, "chapter_id": 2, "book_id": 3}
    keyed = {"page:1": perms(), "chapter:2": perms(roles=[(7, True)], fallback=DENY_OTHERS),
             "book:3": perms(roles=[(5, True)], fallback=DENY_OTHERS)}
    roles = {1: {"admin": True, "view_all": True}, 5: {"admin": False, "view_all": True},
             7: {"admin": False, "view_all": True}}
    assert allowed_roles(page, keyed, roles) == [1, 7]
