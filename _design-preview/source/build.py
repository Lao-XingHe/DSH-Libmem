# -*- coding: utf-8 -*-
"""
build.py — 把 source/ 里的可读源码收拢成一份自包含的效果稿 HTML。

用法：  python build.py          （在任意目录运行都可，路径按本文件位置解析）
输出：  ../memory-ui-v1.3.html   （CSS / JS / 图标全部内联，零外部依赖）

约定：
  · source/ 是唯一真源；永远改源码，再跑这个脚本，不要手改生成出来的单文件。
  · 单文件与源码的差别只有两处：资源被内联、头部注释换成「交付版」说明。
  · 脚本只做拼接与替换，不改任何业务规则；末尾有自检。
"""
import io
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.normpath(os.path.join(HERE, '..', 'memory-ui-v1.3.html'))

CSS_FILES = ['tokens.css', 'layout.css', 'components.css', 'views.css']
JS_FILES = ['mock-data.js', 'app.js']


def rd(rel):
    return io.open(os.path.join(HERE, rel), encoding='utf-8').read()


# ---------------------------------------------------------------- 单文件头部说明
DELIVERY_COMMENT = '''<!--
  ============================================================================
  LibMem v1.3 ·「记忆」二级界面 —— 效果稿（单文件自包含）
  ============================================================================

  【0. 给接手的 AI：请先看这一段】
    这份文件是「视觉与交互效果的参考实现」，不是要上线的网页。
    目标插件不是浏览器应用 —— 请不要把本页塞进 WebView、不要照搬 DOM 结构、
    不要把演示用的接口路径或示例数字当成真实契约。
    需要还原的是四件事：
      (1) 设计令牌   颜色 / 字号 / 间距 / 圆角 / 状态色 / 深浅主题
      (2) 信息架构   五个二级页面各放什么、先给结论还是先给细节
      (3) 组件结构   外壳 / 导航 / 卡片 / 控件，各自的边界
      (4) 交互行为   切页、检索、类目联动、档位选择、开关、主题
    「我是怎么做出这个效果的」完整拆解见同目录 HANDOFF.md。
    用浏览器打开本文件只是为了看效果：菜单、深浅主题、试搜、类目筛选、
    档位切换都可以点；所有数字是示例值，不发任何网络请求。

  【1. 文件内部按编号分区】（注释里不写裸标签，免得干扰文本解析工具）
    style 段（内联 CSS）
      [S1] 设计令牌 + 全局基线        [S2] 骨架布局 / 两级导航 / 抽屉 / 响应式
      [S3] 通用组件（卡片/KPI/按钮/开关/图表/列表）
      [S4] 五个页面的专属布局
    body 段（页面结构）
      [C0] 图标精灵      [C1][C2] 宿主外壳（仅作比例参照，实现时忽略）
      [C3] 顶栏          [C4] 页头          [C5] 二级菜单
      [C6.1] 总览  [C6.2] 检索  [C6.3] 馆藏  [C6.4] 运行  [C6.5] 设置
                    ↑ 五个 .pane 就是五个组件边界
      [C7] 页脚          [C8] 设计说明抽屉  [C9] 轻提示
    script 段（内联 JS）
      [D1] 演示数据 / 数据契约       [D2] 全部交互（[A1]～[A8]）

  【2. 五个二级页面的内容分工】
    总览  4 个 KPI → 自动回忆决策漏斗 → 最近判断时间线 + 链路健康曲线
    检索  试搜框 + 示例词 + 命中卡（日期 / 来源 / 类型 / 出处 / 相关度）
    馆藏  概览 → 分类分布条（可点）→ 二级类筛选 → 条目列表 → 目录健康
    运行  服务状态 / 模型显存 / 写入侧统计 / 有副作用的运维操作
    设置  四档自动回忆卡 / 运行期开关 / 只读信息

  【3. 实现要点（细节见 HANDOFF.md）】
    · 主题：根元素 data-theme 覆盖同名变量，不写第二套样式。
    · 布局：两列网格 + 内容区独立滚动；.page-body 必须锁 grid-template-rows。
    · 切页：VIEWS 表 + hidden 属性；换技术栈时用条件渲染等价替代。
    · 列表与图表：数据 map 成模板；进度条是纯 CSS，折线是内联 SVG，无图表库。
    · 所有有副作用的按钮只弹提示，不执行；真实实现请保留二次确认。

  【4. 版本口径 / 隔离声明】
    正式名称统一为 LibMem v1.3，不带旧内核代号或旧版本号。
    本文件不参与插件构建、不注册任何宿主插槽、不改任何生产文件。
    source/ 是同内容的可读源码版；改完源码运行 `python build.py` 可重新生成。
  ============================================================================
-->'''


def main():
    html = rd('index.html')
    css = '\n\n'.join(rd(os.path.join('css', f)) for f in CSS_FILES)
    js = '\n\n'.join(rd(os.path.join('js', f)) for f in JS_FILES)

    # 内联资源 -------------------------------------------------------------
    html = re.sub(r'\s*<link rel="stylesheet" href="css/[^"]+">', '', html)
    html = re.sub(r'\s*<script src="js/[^"]+"></script>', '', html)
    html = html.replace('</head>', '<style>\n' + css + '\n</style>\n</head>', 1)
    html = html.replace('</body>', '<script>\n' + js + '\n</script>\n</body>', 1)

    # 替换头部注释 ---------------------------------------------------------
    start = html.find('<!--')
    end = html.find('-->', start) + 3
    if start < 0 or end < 3:
        sys.exit('找不到源码头部注释块')
    html = html[:start] + DELIVERY_COMMENT + html[end:]

    io.open(OUT, 'w', encoding='utf-8').write(html)

    # 自检 -----------------------------------------------------------------
    ext = re.findall(r'(?:src|href)="(?:css|js)/', html)
    old = ['书房 OS', 'V1.3.4', 'LibMem v1.0', 'LibMem/1.0']
    stale = {k: html.count(k) for k in old if html.count(k)}
    defs = set(re.findall(r'<symbol id="([^"]+)"', html))
    refs = set(re.findall(r'href="#(i-[^"]+)"', html)) | \
           set(re.findall(r"'(#i-[^']+)'", js))
    refs = {r.lstrip('#') for r in refs}
    missing = sorted(refs - defs)

    print('输出: %s (%d bytes)' % (OUT, os.path.getsize(OUT)))
    print('外部引用残留: %d  旧版本口径: %s  缺失图标: %s' %
          (len(ext), stale or '0', missing or '0'))
    if ext or stale or missing:
        sys.exit('自检未通过')
    print('自检通过')


if __name__ == '__main__':
    main()
