"""微信 4.x sysmsgtemplate 解析测试。

4.x 的成员变动不再是纯文本，而是模板 + 占位符：

    <template><![CDATA["$username$"邀请"$names$"加入了群聊]]></template>
    <link_list><link name="names"><memberlist><member>
        <nickname><![CDATA[张三]]></nickname>
    </member></memberlist></link></link_list>

只解析纯文本会把 "$names$" 当成成员名记进库（真实踩过），
这些用例锁定「先渲染占位符再解析」的行为。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from wxmon.parser import (  # noqa: E402
    expand_sysmsgtemplate, looks_like_member_change, parse_system_message)

INVITE_TPL = """10000000001@chatroom:
<sysmsg type="sysmsgtemplate">
  <sysmsgtemplate>
    <content_template type="tmpl_type_profile">
      <plain><![CDATA[]]></plain>
      <template><![CDATA["$username$"邀请"$names$"加入了群聊]]></template>
      <link_list>
        <link name="username" type="link_profile">
          <memberlist>
            <member>
              <username><![CDATA[wxid_demo0000000011]]></username>
              <nickname><![CDATA[1]]></nickname>
            </member>
          </memberlist>
        </link>
        <link name="names" type="link_profile">
          <memberlist>
            <member>
              <username><![CDATA[wxid_demo0000000012]]></username>
              <nickname><![CDATA[虚拟]]></nickname>
            </member>
          </memberlist>
          <separator><![CDATA[、]]></separator>
        </link>
      </link_list>
    </content_template>
  </sysmsgtemplate>
</sysmsg>"""

QR_TPL = """10000000001@chatroom:
<sysmsg type="sysmsgtemplate">
  <sysmsgtemplate>
    <content_template type="tmpl_type_profile">
      <template><![CDATA["$adder$"通过扫描"$from$"分享的二维码加入群聊]]></template>
      <link_list>
        <link name="adder" type="link_profile"><memberlist><member>
          <nickname><![CDATA[新同学]]></nickname>
        </member></memberlist></link>
        <link name="from" type="link_profile"><memberlist><member>
          <nickname><![CDATA[老同学]]></nickname>
        </member></memberlist></link>
      </link_list>
    </content_template>
  </sysmsgtemplate>
</sysmsg>"""


def test_expand_replaces_placeholders():
    out = expand_sysmsgtemplate(INVITE_TPL)
    assert "$username$" not in out
    assert "$names$" not in out
    assert "虚拟" in out
    assert "加入了群聊" in out


def test_expand_handles_qr_template():
    out = expand_sysmsgtemplate(QR_TPL)
    assert "$adder$" not in out
    assert "新同学" in out
    assert "老同学" in out


def test_expand_passes_plain_text_through():
    plain = '"张三"邀请"李四"加入了群聊'
    assert expand_sysmsgtemplate(plain) == plain


def test_expand_returns_raw_when_link_data_missing():
    """模板有占位符但缺 link 数据时，返回原文而不是拼出错名字。"""
    broken = ('<sysmsg type="sysmsgtemplate"><sysmsgtemplate>'
              '<content_template>'
              '<template><![CDATA["$username$"退出了群聊]]></template>'
              '</content_template></sysmsgtemplate></sysmsg>')
    out = expand_sysmsgtemplate(broken)
    # 未替换成功就原样返回，交给上层判为解析失败
    assert "$username$" in out


def test_parse_join_binds_real_name_and_operator():
    ev = parse_system_message(INVITE_TPL)
    assert ev is not None
    assert ev.action == "join"
    assert ev.name == "虚拟"
    assert ev.operator == "1"
    # 绝不能把占位符当名字
    assert "$" not in ev.name


def test_looks_like_member_change_on_template():
    assert looks_like_member_change(INVITE_TPL) is True
    assert looks_like_member_change(QR_TPL) is True


def test_looks_like_member_change_rejects_unrelated():
    assert looks_like_member_change('"张三"拍了拍"李四"') is False
    assert looks_like_member_change("普通聊天内容") is False
