"""解析器单元测试：python -m pytest tests -q"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from wxmon.models import LEAVE, KICK, SELF_LEAVE, JOIN, UNKNOWN  # noqa: E402
from wxmon.parser import normalize, parse_system_message  # noqa: E402


def p(text):
    return parse_system_message(text)


class TestLeave:
    def test_plain(self):
        ev = p('"张三"退出了群聊')
        assert ev and ev.action == LEAVE and ev.name == "张三"

    def test_cn_quote(self):
        ev = p('“李四”退出了群聊')
        assert ev and ev.action == LEAVE and ev.name == "李四"

    def test_u2005_space(self):
        ev = p('"王五"\u2005退出了群聊')
        assert ev and ev.action == LEAVE and ev.name == "王五"

    def test_trailing_newline(self):
        ev = p('"张三"退出了群聊\n')
        assert ev and ev.name == "张三"

    def test_emoji_name(self):
        ev = p('"🐱小王"退出了群聊')
        assert ev and ev.name == "🐱小王"

    def test_name_with_brackets(self):
        ev = p('"市场部-张三(A组)"退出了群聊')
        assert ev and ev.name == "市场部-张三(A组)"


class TestKick:
    def test_by_self(self):
        ev = p('你将"赵六"移出了群聊')
        assert ev and ev.action == KICK and ev.name == "赵六" and ev.operator == "你"

    def test_by_owner(self):
        ev = p('"群主"将"钱七"移出了群聊')
        assert ev and ev.action == KICK and ev.name == "钱七" and ev.operator == "群主"

    def test_kicked_self(self):
        ev = p('你被"孙八"移出了群聊')
        assert ev and ev.action == KICK


class TestSelfLeave:
    def test_self(self):
        ev = p("你退出了群聊")
        assert ev and ev.action == SELF_LEAVE and ev.name == "你"


class TestJoin:
    def test_invite(self):
        ev = p('"周九"邀请"吴十"加入了群聊')
        assert ev and ev.action == JOIN and ev.name == "吴十" and ev.operator == "周九"

    def test_qrcode(self):
        ev = p('"郑十一"通过扫描"你"分享的二维码加入群聊')
        assert ev and ev.action == JOIN and ev.name == "郑十一"


class TestNonMember:
    def test_rename(self):
        ev = p('"王五"修改群名为"测试群"')
        assert ev and ev.action == UNKNOWN

    def test_text(self):
        assert p("今天下午三点开会") is None

    def test_empty(self):
        assert p("") is None
        assert p("   ") is None


class TestNormalize:
    def test_zero_width(self):
        assert normalize("张\u200b三") == "张 三" or normalize("张\u200b三") == "张三"

    def test_multi_space(self):
        assert normalize("a   b") == "a b"


class TestNoQuotes:
    """部分微信版本的群系统消息没有引号。"""

    def test_leave_bare(self):
        ev = p("张三退出了群聊")
        assert ev and ev.action == LEAVE and ev.name == "张三"

    def test_kick_self_bare(self):
        ev = p("你将张三移出了群聊")
        assert ev and ev.action == KICK and ev.name == "张三" and ev.operator == "你"

    def test_kick_by_bare(self):
        ev = p("群主将钱七移出了群聊")
        assert ev and ev.action == KICK and ev.name == "钱七" and ev.operator == "群主"

    def test_kicked_me_bare(self):
        ev = p("你被孙八移出了群聊")
        assert ev and ev.action == KICK and ev.name == "你" and ev.operator == "孙八"

    def test_join_invite_bare(self):
        ev = p("周九邀请吴十加入了群聊")
        assert ev and ev.action == JOIN and ev.name == "吴十" and ev.operator == "周九"

    def test_join_scan_bare(self):
        ev = p("郑十一通过扫描你分享的二维码加入群聊")
        assert ev and ev.action == JOIN and ev.name == "郑十一"

    def test_mixed_operator_bare(self):
        """操作者无引号、被踢者有引号。"""
        ev = p('群主将"李四"移出了群聊')
        assert ev and ev.action == KICK and ev.name == "李四" and ev.operator == "群主"

    def test_mixed_call_you(self):
        ev = p('你将"张三"移出了群聊')
        assert ev and ev.action == KICK and ev.name == "张三" and ev.operator == "你"


def test_match_display_name():
    from wxmon.parser import match_display_name
    cands = {"wxid_a": "张三", "wxid_b": "李 四"}
    assert match_display_name("张三", cands) == "wxid_a"
    assert match_display_name("李四", cands) == "wxid_b"
    assert match_display_name("不存在", cands) is None
