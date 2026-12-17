"""Small original books shared by the offline quality tests."""

from ebooklib import epub

# Each entry is a spine item: href, navigation label, source title and body.
# Numeric navigation labels let the parser fall back to headings or raw titles.
BOOKS = {
    "en": [
        ("text/z.xhtml", "Fog", "Part I",
         "<h1>At dawn</h1><p><span>F</span>og hid the <em>red</em> buoy.</p>"),
        ("text/a.xhtml", "Bell", "Part II",
         "<blockquote>One ring.<br/>Then two.</blockquote><p>We turned east.</p>"),
        ("text/m.xhtml", "Harbor", "Part III",
         "<p>The harbor lights\ncame into view.</p><p>Home at last!</p>"),
    ],
    "zh": [
        ("text/boat.xhtml", "渡口", "第一章",
         '<p>小船泊在汀洲<a id="ref" role="doc-noteref" href="../notes/end.xhtml#n1">[1]</a>旁。</p>'
         '<p>月亮升起来了。</p>'),
        ("notes/end.xhtml", "注释", "注释",
         '<aside id="n1" role="doc-footnote"><p>[1] 水边的<em>小洲</em>。'
         '<a href="../text/boat.xhtml#ref">返回</a></p></aside>'),
    ],
    "ja": [
        ("text/market.xhtml", "1", "第一話",
         "<section><h2>朝の市場</h2><p>「何を買う？」</p>"
         "<ul><li>赤い<span>りんご</span>。</li><li>青い梅。</li></ul>"
         "<script>hidden()</script></section>"),
    ],
    "es": [
        ("text/cafe.xhtml", "1", "Caf&#233; &amp; limón",
         "<p>¡Qué&#160;d&#xED;a! —dijo <strong>Inés</strong>.</p>"
         "<p>¿Otro café, se&#241;or?</p>"),
    ],
    "markup": [
        ("story.xhtml", "1", "Story",
         '<h2><img src="art.jpg"/><span class="caption">Sketch</span>旅</h2>'
         '<p><ruby>東京<rp>(</rp><rt>とうきょう</rt><rp>)</rp></ruby>'
         '<span hidden="hidden">A</span><span aria-hidden="true">B</span>'
         '<span style="color:red; DISPLAY: none !important">C</span>'
         '<svg><rect/></svg><svg><text>D</text></svg><ruby>旅</ruby>'
         '<svg aria-hidden="true"><text>Hidden</text></svg><span epub:type="pagebreak">12</span>'
         '<span role="doc-pagebreak">13</span>へ。</p>'),
    ],

    "links": [
        ("story.xhtml", "Story", "Story",
         "<p>" + "".join(f'X<a href="#fn{i}">[1]</a>' for i in range(300)) + "</p>"
         + "".join(f'<aside id="fn{i}">Note {i}</aside>' for i in range(300))
         + '<p id="fn0">Duplicate ID</p>'),
    ],
}


def write_book(path, language="en"):
    book = epub.EpubBook()
    book.set_identifier(f"quality-{language}")
    book.set_language(language)
    book.set_title("Tide Tables")
    book.add_author("Ada Mar")
    for index, (href, label, title, body) in enumerate(BOOKS[language], 1):
        # Preserve the original title and character references for the reader.
        content = (f'<html xmlns="http://www.w3.org/1999/xhtml" lang="{language}">'
                   f'<head><title>{title}</title></head><body>{body}</body></html>')
        item = epub.EpubItem(uid=f"c{index}", file_name=href, media_type="application/xhtml+xml",
                             content=content.encode("utf-8"))
        book.spine.append(item)
        book.toc.append(epub.Link(href, label, item.id))
    # Deliberately disagree with both the spine and the alphabetical order.
    for item in reversed(book.spine):
        book.add_item(item)
    book.add_item(epub.EpubNav())
    book.add_item(epub.EpubNcx())
    epub.write_epub(str(path), book)


def write_anchored_book(path, navigation):
    book = epub.EpubBook()
    book.set_identifier("anchors")
    book.set_title("Tides")
    item = epub.EpubHtml(uid="story", file_name="story.xhtml",
                         content='<body><h2 id="a">Dawn</h2><p>Low.</p><a id="b"/><p>High.</p></body>')
    book.add_item(item)
    book.spine = [item]
    book.toc = [epub.Link("story.xhtml#a", "Morning"), epub.Link("story.xhtml#b", "Evening")]
    book.add_item(epub.EpubNav() if navigation == "nav" else epub.EpubNcx())
    epub.write_epub(str(path), book)
