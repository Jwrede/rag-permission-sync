from rag_permsync.answer import contains_fact
from rag_permsync.index import split_markdown
from rag_permsync.seed import expected_visibility
from rag_permsync.sync import payload_entity


def test_split_markdown_at_level_two_headings():
    md = "# Title\n\n## A\nfirst\n\n## B\nsecond\nline\n"
    assert split_markdown(md) == [("A", "first"), ("B", "second\nline")]


def test_payload_entity_uses_related_item_type():
    assert payload_entity({"event": "permissions_update", "related_item": {"id": 28, "type": "book"}}) == ("book", 28)
    assert payload_entity({"event": "recycle_bin_restore", "related_item": None}) == (None, None)


def test_contains_fact_tolerates_hyphen_case_and_plural():
    assert contains_fact("We can promise a 10-week lead time.", "10 weeks")
    assert contains_fact("rated on a Five-Point scale", "five-point")
    assert not contains_fact("I could not find it.", "12 percent")


def test_seed_visibility_from_front_matter():
    vis = expected_visibility()
    assert ("dev", "pricing-and-discounts") in vis
    assert ("anna", "salary-bands-2027") not in vis
    assert ("eve", "canteen-and-parking") in vis
    assert len(vis) == 55
