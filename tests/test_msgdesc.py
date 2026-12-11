"""msgdesc.describe_msg_content 的单元测试。

这些用例锁定一个易回归点：微信把图片/视频/语音的元信息放在 XML 属性里，
直接展示 content 会看到 `<img aeskey=...>`。任何改动都要保持「人话」输出。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from wxmon.msgdesc import describe_msg_content  # noqa: E402


def test_text_passthrough():
    assert describe_msg_content(1, "wxid_abc:\n你好呀") == "你好呀"


def test_text_without_sender_prefix():
    assert describe_msg_content(1, "没有前缀的文本") == "没有前缀的文本"


def test_image_reports_size_and_dimensions():
    xml = 'wxid_a:\n<msg><img cdnthumbwidth="65" cdnthumbheight="144" length="2915"/></msg>'
    out = describe_msg_content(3, xml)
    assert out.startswith("[图片]")
    assert "65×144" in out
    assert "KB" in out
    # 不能把 XML 标签漏出去
    assert "<img" not in out


def test_image_without_dimensions():
    out = describe_msg_content(3, "wxid_a:\n<msg><img md5=\"x\"/></msg>")
    assert out == "[图片]"


def test_voice_uses_milliseconds():
    out = describe_msg_content(34, 'x:\n<msg><voicemsg voicelength="3940"/></msg>')
    assert out == "[语音] 3.9″"


def test_video_playlength_and_dimensions():
    out = describe_msg_content(
        43, 'x:\n<msg><videomsg playlength="7" cdnthumbwidth="162" '
            'cdnthumbheight="288"/></msg>')
    assert "[视频]" in out
    assert "7″" in out
    assert "162×288" in out


def test_emoji_desc():
    out = describe_msg_content(47, 'x:\n<msg><emoji desc="doge"/></msg>')
    assert out == "[表情] doge"


def test_emoji_without_desc():
    assert describe_msg_content(47, "x:\n<msg><emoji md5=\"a\"/></msg>") == "[表情]"


def test_file_appmsg_takes_filename_and_size():
    xml = ('x:\n<msg><appmsg><title>t</title><type>6</type>'
           "<totallen>2937856</totallen>"
           "<appattach><title>季度报告.pdf</title></appattach></appmsg></msg>")
    out = describe_msg_content(49, xml)
    assert out.startswith("[文件]")
    assert "季度报告.pdf" in out
    assert "2.8MB" in out


def test_link_appmsg_keeps_title():
    xml = 'x:\n<msg><appmsg><title>好文推荐</title><type>5</type></appmsg></msg>'
    assert describe_msg_content(49, xml) == "[链接] 好文推荐"


def test_appmsg_type_4_is_also_appmsg():
    """微信 4.x 里 local_type=4 也是 appmsg（早期会显示成 [消息(4)]）。"""
    xml = 'x:\n<msg><appmsg><title>示例</title><type>5</type></appmsg></msg>'
    out = describe_msg_content(4, xml)
    assert "消息(4)" not in out
    assert "链接" in out or "示例" in out


def test_location_and_card():
    assert describe_msg_content(48, 'x:\n<msg><location label="南山区"/></msg>') \
        == "[位置] 南山区"
    assert describe_msg_content(42, 'x:\n<msg><card nickname="张三"/></msg>') \
        == "[名片] 张三"


def test_unknown_type_degrades_gracefully():
    out = describe_msg_content(9999, "x:\n<msg/>")
    assert out.startswith("[")
    assert "9999" in out or "消息" in out
