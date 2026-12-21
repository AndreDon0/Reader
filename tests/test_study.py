"""Model and import checks that need neither a GPU nor a database."""

import json
from io import BytesIO
from zipfile import ZipFile

import pytest
import requests
from pydantic import ValidationError

import config
from models import Language
from utils import translation as mt
from utils.ebooks import read_book
from utils.ocr import group_bubbles
from web.auth import SESSION_AGE, account_target


def request(mode="word", **choices):
    return mt.StudyRequest(mode=mode, target="ru", index=1, **choices)


def test_limited_context_and_unicode_selection():
    text = "你好吗？𠮷祥在书店。明天再来！"
    req = request(start=7)
    data = mt.passage(req, ["前" * 800, text, "下" * 800], "Title", "Chapter")
    assert data["source"] == ["𠮷祥在书店。"]
    assert data["selection"] == "书" and data["offset"] == 3
    assert data["marked"] == "𠮷祥在⟦书⟧店。"
    assert len(data["before"]) <= 350 and data["before"].endswith("你好吗？")
    assert len(data["after"]) <= 350 and data["after"].startswith("明天再来！")
    value = {"term": "书店", "reading": "shūdiàn", "meaning": "книжный магазин",
             "context": {"translation": "Он в книжном магазине.", "reading": "Jíxiáng zài shūdiàn."},
             "note": "", "parts": [{"text": "书", "reading": "shū", "meaning": "книга"}]}
    result = mt.validate_answer(value, req, data, Language.CHINESE)
    assert result["start"] == 7 and result["context"]["source"] == "𠮷祥在书店。"
    assert result["context"]["translation"] == value["context"]["translation"]
    with pytest.raises(ValueError):
        mt.validate_answer({**value, "term": "在"}, req, data, Language.CHINESE)
    with pytest.raises(ValueError):
        mt.validate_answer(value, req, {**data, "exact": True}, Language.CHINESE)


def test_repeated_characters_and_manual_selection():
    req = request(start=3, end=4)
    data = mt.passage(req, ["标题", "书店和书架"], "Book", "Title")
    answer = dict(term="书店", reading="shūdiàn", meaning="магазин", note="", parts=[])
    with pytest.raises(ValueError):
        mt.validate_answer(answer, req, data, Language.CHINESE)
    selected = request("sentence", start=3, end=5, exact=True)
    assert mt.passage(selected, ["", "书店和书架"], "", "")["source"] == ["书架"]


def test_word_gloss_keeps_the_sense_and_drops_bad_extras():
    req = request()
    data = mt.passage(req, ["", "书店"], "", "")
    answer = dict(term="书店", reading="shūdiàn", meaning="книжный магазин", note="собираются一起去 пойти",
                  context={"translation": "Книжный магазин.", "reading": "Shūdiàn."},
                  parts=[dict(text="书店", reading="shūdiàn", meaning="магазин"),
                         dict(text="书", reading="shū", meaning="книга")])
    result = mt.validate_answer(answer, req, data, Language.CHINESE)
    assert result["meaning"] == "книжный магазин"
    assert result["parts"] == [answer["parts"][1]]
    assert result["note"] == ""
    with pytest.raises(ValueError):
        mt.validate_answer({**answer, "meaning": "书店"}, req, data, Language.CHINESE)


def test_sentences_and_whole_bubble():
    parts = ["Context", 'The price is 1.50. “Shall we go?” Yes.', "Then they left."]
    line = mt.passage(request("sentence", start=22), parts, "", "")
    assert line["source"] == ["“Shall we go?”"]
    bubble = mt.passage(request("sentence", start=22, page=1), parts, "", "")
    assert bubble["source"] == [parts[1]]
    assert bubble["after"] == "Then they left."


def test_chunks_are_lossless_and_bounded():
    line = "这是一行字。𠮷" * 401 + "tail"
    chunks = mt.blocks("Title", line)
    assert "".join(chunks[1:]) == line
    assert max(map(len, chunks)) <= 500
    with pytest.raises(ValueError):
        mt.passage(request("easy", count=3), chunks, "", "")
    with pytest.raises(ValueError):
        mt.passage(request("word", start=600), chunks, "", "")
    with pytest.raises(ValidationError):
        request(count=11)
    with pytest.raises(ValidationError):
        request(prompt="user supplied source")
    with pytest.raises(ValidationError):
        request("ask", question="x" * 401)


@pytest.mark.parametrize("language", list(Language))
def test_multilingual_instructions_are_not_fixed_to_chinese_or_english(language):
    req = request("sentence")
    data = mt.passage(req, ["", "A tiny sample."], "A", "B")
    payload = mt.model_request(req, language, data)
    assert language.name.title() in payload["messages"][0]["content"]
    assert "Russian" in payload["messages"][0]["content"]
    assert payload["response_format"]["json_schema"]["strict"]
    assert not payload["stream"]
    assert json.loads(payload["messages"][1]["content"])["source"] == data["source"]


def test_alignment_and_translation_guards():
    easy = request("easy", count=2)
    data = mt.passage(easy, ["", "你好", "谢谢"], "", "")
    schema = mt.model_request(easy, Language.CHINESE, data)["response_format"]["json_schema"]["schema"]
    translations = schema["properties"]["translations"]
    assert translations["minItems"] == translations["maxItems"] == 2
    for values in (["Привет"], ["Привет", "谢谢"], ["", "Спасибо"], [True, "Спасибо"]):
        with pytest.raises(ValueError):
            mt.validate_answer({"translations": values}, easy, data, Language.CHINESE)
    tokens = [{"text": "你", "reading": "nǐ"}, {"text": "好", "reading": "hǎo"}]
    assert mt.validate_answer({"tokens": tokens}, request("ruby"), data, Language.CHINESE)["tokens"] == tokens
    with pytest.raises(ValueError):
        mt.validate_answer({"tokens": tokens[::-1]}, request("ruby"), data, Language.CHINESE)
    mixed = {"source": ["你  好！"]}
    result = mt.validate_answer({"tokens": tokens}, request("ruby"), mixed, Language.CHINESE)
    assert "".join(t["text"] for t in result["tokens"]) == "你  好！"
    with pytest.raises(ValueError):
        mt.validate_answer({"tokens": tokens[:1]}, request("ruby"), mixed, Language.CHINESE)
    with pytest.raises(ValueError):
        mt.validate_answer({"translations": ["Привет!"]}, mt.StudyRequest(
            mode="easy", index=0, target="en"
        ), {"source": ["Привет!"]}, Language.RUSSIAN)


def test_pronunciation_uses_original_punctuation_and_ranges():
    line = "“It’s a ten-minute walk,” she said."
    words = ["It's", " a", "ten-minute", "walk", "”", ",", "she", "said"]
    tokens = [{"text": word, "reading": "x"} for word in words]
    answer = mt.validate_answer({"tokens": tokens}, request("ruby"), {"source": [line]}, Language.ENGLISH)
    assert "".join(item["text"] for item in answer["tokens"]) == line
    assert [item["text"] for item in answer["tokens"] if item["reading"]] == [
        "It’s", "a", "ten-minute", "walk", "she", "said"
    ]
    tokens[2]["text"] = "two-minute"
    with pytest.raises(ValueError):
        mt.validate_answer({"tokens": tokens}, request("ruby"), {"source": [line]}, Language.ENGLISH)


@pytest.mark.parametrize("bad", ["\x00", "\ud800", 42, "  "])
def test_invalid_answers_never_reach_the_cache(bad):
    with pytest.raises(ValueError):
        mt.validate_answer({"answer": bad}, request("ask"), {"source": ["Hello"]}, Language.ENGLISH)


def test_corrective_retry_and_server_error(monkeypatch):
    monkeypatch.setattr(config, "LLM_BASE_URL", "http://model.test/v1")
    monkeypatch.setattr(config, "LLM_MODEL", "test-model")
    monkeypatch.setattr(config, "LLM_TIMEOUT", (2, 60))
    monkeypatch.setattr(config, "LLM_TEMPERATURE", .1)
    monkeypatch.setattr(config, "LLM_RETRIES", 1)
    monkeypatch.setitem(config.LLM_MAX_TOKENS, "sentence", 456)
    req = request("sentence")
    data = mt.passage(req, ["", "你好！"], "", "")
    payload = mt.model_request(req, Language.CHINESE, data)
    assert payload["model"] == "test-model" and payload["temperature"] == .1
    assert payload["max_tokens"] == 456
    sent = []
    replies = ["{", '{"translation":"Привет!", "reading":"nǐ hǎo"}', 503, "{}", "{}"]

    def fake(session, url, **kwargs):
        assert not session.trust_env and not kwargs["allow_redirects"]
        assert kwargs["timeout"] == (2, 60)
        assert url == "http://model.test/v1/chat/completions"
        sent.append(kwargs["json"])
        reply = replies.pop(0)
        response = requests.Response()
        response.status_code = 503 if reply == 503 else 200
        response._content = json.dumps({"choices": [{"message": {"content": reply}}]}).encode()
        return response

    monkeypatch.setattr(requests.Session, "post", fake)
    assert mt.translate(payload, req, data, Language.CHINESE)["translation"] == "Привет!"
    assert len(sent) == 2 and sent[0] != sent[1]
    with pytest.raises(mt.Unavailable):
        mt.translate(payload, req, data, Language.CHINESE)
    assert len(sent) == 3
    with pytest.raises(mt.InvalidAnswer):
        mt.translate(payload, req, data, Language.CHINESE)
    assert len(sent) == 5
    monkeypatch.setattr(config, "LLM_RETRIES", 0)
    replies.append("{}")
    with pytest.raises(mt.InvalidAnswer):
        mt.translate(payload, req, data, Language.CHINESE)
    assert len(sent) == 6


def test_grouping_preserves_balloons_and_vertical_reading_order():
    def row(x, y, w, h, text):
        return dict(x=x, y=y, w=w, h=h, text=text, vertical=h > w)

    lines = [row(100, 50, 20, 70, "明天"), row(75, 50, 20, 70, "见！"), row(250, 80, 120, 25, "朋友")]
    groups = group_bubbles(lines, 400, 200, Language.CHINESE)
    assert [g["text"] for g in groups] == ["明天见！", "朋友"]
    assert groups[0]["lines"][1]["start"] == 2
    assert groups[0]["lines"][0]["x"] == .25
    lines = [row(10, 10, 140, 20, "Good"), row(10, 45, 120, 20, "morning!")]
    assert group_bubbles(lines, 300, 150, Language.ENGLISH)[0]["text"] == "Good morning!"


@pytest.mark.parametrize("codec", ["utf-8-sig", "utf-16", "gb18030", "big5"])
def test_txt_headings_and_encodings(codec):
    text = "第一章 早晨\n窗外的雨\n第二章 午後\n再見"
    title, chapters = read_book("小說.txt", text.encode(codec), codec if codec == "big5" else "auto")
    assert title == "小說" and chapters == [("第一章 早晨", "窗外的雨"), ("第二章 午後", "再見")]
    _, chunks = read_book("novel.txt", b"z" * 12300)
    assert "".join(body for _, body in chunks) == "z" * 12300


@pytest.mark.parametrize("text,codec", [
    ("Глава 2\nПервый поезд", "cp1251"), ("第2話\n読みます", "shift_jis"),
    ("제 2장\n안녕하세요", "euc_kr"), ("Capítulo 2\nMañana", "cp1252"),
])
def test_multilingual_headings_and_manual_encoding(text, codec):
    assert read_book("test.txt", text.encode(codec), codec)[1] == [tuple(text.splitlines())]


def test_long_imports_and_adjacent_headings_are_lossless():
    body = "晴" * 180005
    _, sections = read_book("a.txt", ("第一卷\n第一章\n" + body).encode())
    assert sections[0][0] == "第一卷 · 第一章"
    assert all(len(text) <= 80000 for _, text in sections)
    assert "".join(text for _, text in sections) == body
    with pytest.raises(ValueError):
        read_book("a.txt", b"Chapter 1\nhello\n" * 10001)


def test_epub_in_spine_order_and_text_only():
    data = BytesIO()
    with ZipFile(data, "w") as archive:
        archive.writestr("META-INF/container.xml", '<container><rootfile full-path="Book/content.opf"/></container>')
        archive.writestr("Book/content.opf", """<package xmlns="urn:epub"><metadata><title>测试</title></metadata>
          <manifest><item id="a" media-type="application/xhtml+xml" href="a.xhtml"/>
          <item id="b" media-type="application/xhtml+xml" href="b%202.xhtml"/>
          <item id="n" media-type="application/xhtml+xml" href="nav.xhtml" properties="nav"/></manifest>
          <spine><itemref idref="n"/><itemref idref="b"/><itemref idref="a"/></spine></package>""")
        archive.writestr("Book/a.xhtml", '<h2>A</h2><p>你好<rt>nǐ hǎo</rt><br/>朋友</p>')
        archive.writestr("Book/b 2.xhtml", '<h1>B</h1><p>Hello</p><script>hidden</script><img src="network">')
    assert read_book("x.epub", data.getvalue()) == ("测试", [("B", "Hello"), ("A", "你好\n朋友")])
    for name, content in (("x.epub", b"invalid"), ("x.txt", b"\0binary"), ("x.bin", b"content")):
        with pytest.raises(ValueError):
            read_book(name, content)


def test_reader_sign_in_return_and_lifetime():
    assert SESSION_AGE == 30 * 24 * 3600
    assert account_target("/books/1/chapters/2") == "/books/1/chapters/2"
    assert account_target("//elsewhere.test/") == "/account"
