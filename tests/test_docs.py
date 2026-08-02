from tools.validate_mermaid import extract_mermaid_blocks


def test_phase_5_4_guide_has_required_mermaid_diagrams():
    blocks = extract_mermaid_blocks()
    assert len(blocks) >= 7
    combined = "\n".join(source for _path, _line, source in blocks)
    for concept in (
        "company_discovery_state", "Add and discover", "Connected peer",
        "Registry worker", "Durable scrape request", "Pending reconciliation",
    ):
        assert concept in combined
