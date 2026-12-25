from costing_agent.msg_files import safe_name


def test_safe_name_strips_path_characters_and_keeps_extension():
    assert safe_name('GA: rev "3"/final.pdf') == "GA_ rev _3__final.pdf"
    assert safe_name("..\\..\\evil.exe").startswith("_") or "\\" not in safe_name("..\\..\\evil.exe")
    long = "x" * 300 + ".pdf"
    assert safe_name(long).endswith(".pdf") and len(safe_name(long)) <= 120
    assert safe_name("   ") == "attachment"
