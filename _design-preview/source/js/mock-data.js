/* ==========================================================================
   [D1] mock-data.js — 演示数据 / 数据契约
   --------------------------------------------------------------------------
   这个文件是「假数据层」：不发请求、不读写文件，只把一份对象挂到
   window.LIBMEM_MOCK，供 [D2] app.js 渲染。接手时整层替换成真实数据源，
   页面组件不用改，只要保持下面这些字段形状：

     LIBMEM_MOCK = {
       MODES:      [{ key, label, hint }, ...]        // 自动回忆四档
       CATEGORIES: [{ name, count, subs: string[],
                      entries: [{ date, sub, type, text }, ...] }, ...]
       HITS:       [{ date, source, type, score, keywords: string[],
                      text, ref }, ...]               // 检索命中
       TOTAL:      number                            // 馆藏总条数
     }

   字段语义 / 渲染位置：
     MODES[].label|hint  档位卡标题与说明（文案来自插件既有定义，不要另编）
     CATEGORIES[].count  类目条右侧数字 + 分布条宽度（按最大值归一化）
     CATEGORIES[].subs   二级类筛选 chips
     entries[]           右侧条目列表，sub 用于二级筛选，type 是标签
     HITS[].score        0~1，右侧相关度数字 + 分数条宽度
     HITS[].keywords     仅演示用的本地过滤词；真实实现由检索服务返回
     HITS[].ref          出处路径，等宽字体显示

   ⚠️ 所有数字、日期、文本都是示例值，用于看排版；不是运行状态，别当成真实
      数据契约。页面里写死的 KPI / 曲线 / 时间线同理，都要接真实数据。
   ========================================================================== */
;(function (global) {
  'use strict'

  /* 四档：label / hint 一字不改，取自 lib/recall.js 的 RECALL_MODES */
  var MODES = [
    { key: 'off', label: '不自动翻（只留工具）', hint: '不主动检索；要记忆时点名让我查，或我按需调 libmem_search。' },
    { key: 'strict', label: '只认点名与回溯词', hint: '你说「查记忆 / 还记得 / 上次」这类话才翻，其余一律不翻（最省 token）。' },
    { key: 'smart', label: '自动判断（默认）', hint: '点名与回溯词、问句、长消息都翻；寒暄与斜杠命令不翻。' },
    { key: 'eager', label: '每条都翻（最积极）', hint: '每条真人消息都先翻一次记忆，只跳过寒暄与斜杠命令。' }
  ]

  /* 一级类目与二级类目来自 docs/馆藏分类工作表格.md */
  var CATEGORIES = [
    {
      name: '软件与代码', count: 412,
      subs: ['插件与扩展', '检索与索引', '版本与发布', '调试与修复', '接口与集成', '架构与设计'],
      entries: [
        { date: '11-05', sub: '插件与扩展', type: '决策', text: '记忆入口改用官方 sidebar.panellist + main 成对插槽，DOM 注入那套停用但保留回滚开关。' },
        { date: '11-05', sub: '检索与索引', type: '事实', text: '双门检索的召回分与重排分要分开记，之前混在一起导致 top-k 解释不清。' },
        { date: '11-04', sub: '调试与修复', type: '问题', text: 'client.js 上一版用了自造字段名 svc.state / rec.stats.judged，页面永远读到空，已按真实报文对齐。' },
        { date: '11-03', sub: '接口与集成', type: '事实', text: '/libmem/* 一律走页面同源相对路径，桌面端不需要处理跨域。' }
      ]
    },
    {
      name: '数据与评测', count: 268,
      subs: ['基准与榜单', '指标与统计', '实验与对比', '数据集与处理', '模型效果'],
      entries: [
        { date: '11-04', sub: '指标与统计', type: '决策', text: '真正的三个指标是重复交代率、矛盾率、找回成本；图书馆符合度不当成绩。' },
        { date: '11-04', sub: '基准与榜单', type: '事实', text: 'IFLA 五功能出卷跑到 95.8%，但那考的是「像不像图书馆」，已记为跑偏实证。' },
        { date: '11-03', sub: '实验与对比', type: '数据', text: '规范控制改写实测无收益：top-8 重合 100%，查询改写默认关。' },
        { date: '11-01', sub: '数据集与处理', type: '事实', text: '引文边 478 条，覆盖 49.7%；参见边 1387 条，覆盖 409 个词。' }
      ]
    },
    {
      name: '系统与运维', count: 197,
      subs: ['服务与部署', '定时与任务', '网络与证书', '配置与环境', '日志与监控', '数据与备份'],
      entries: [
        { date: '11-05', sub: '服务与部署', type: '事实', text: '内核进程 spawned，PID 13688，端口 8768，冷库轮询已启动。' },
        { date: '11-05', sub: '配置与环境', type: '事实', text: 'projectRoot 指向 D:\\Deepseek Harness\\dsh-libmem\\v2，必须含 config.yaml。' },
        { date: '11-04', sub: '定时与任务', type: '决策', text: 'bridgePoller 关掉不报错，但新记忆永远搜不到 —— 属于静默故障，要在界面上显式提示。' },
        { date: '11-02', sub: '数据与备份', type: '操作', text: 'libmem-backup.py 每周导出一次冷库与索引，保留最近四份。' }
      ]
    },
    {
      name: '内容与创作', count: 143,
      subs: ['图像生成', '文本写作', '提示词', '音视频', '设计与排版'],
      entries: [
        { date: '11-03', sub: '提示词', type: '事实', text: 'Qwen 画图提示词里「二次元厚涂」与「写实」不要同时出现，出图会互相打架。' },
        { date: '11-02', sub: '文本写作', type: '偏好', text: '写 Gitee README 时先给结论，再给证据，最后才放实现细节。' },
        { date: '11-01', sub: '设计与排版', type: '偏好', text: '深色界面里分隔线用 1px 半透明白，别用实色，容易脏。' },
        { date: '10-30', sub: '图像生成', type: '操作', text: '生图判断四档：不生 / 只认点名 / 自动判断 / 每张都生。' }
      ]
    },
    {
      name: '研究与学习', count: 112,
      subs: ['文献与方法', '知识整理', '学习计划'],
      entries: [
        { date: '11-04', sub: '文献与方法', type: '决策', text: '图书馆学是方法论供应商，不是产品定义；产品定义是让 AI 别忘、别乱、别重复问。' },
        { date: '11-03', sub: '知识整理', type: '事实', text: '借 LIS 的沿革 / 著录 / 受控词表 / 聚合 / 引文；不借分类号、排架、词族。' },
        { date: '10-28', sub: '学习计划', type: '计划', text: '评测卷 V3 重编排：先定题目审视结论，再出方向卡，最后才建卷。' }
      ]
    },
    {
      name: '工作与职业', count: 74,
      subs: ['求职与简历', '项目与交付', '协作与沟通'],
      entries: [
        { date: '11-02', sub: '项目与交付', type: '计划', text: '2.0 判据：默认答案从「最像的 N 条」变成「现在的状态是什么 + 依据是什么」。' },
        { date: '10-29', sub: '协作与沟通', type: '偏好', text: '汇报里不要堆功能清单，先说这次改动减少了哪一次重复交代。' },
        { date: '10-24', sub: '项目与交付', type: '事实', text: '记忆插件只做信息管理层，不做成「AI 图书馆」这个角色。' }
      ]
    },
    {
      name: '生活与个人', count: 47,
      subs: ['健康与运动', '日程与安排', '消费与记账', '家庭与社交'],
      entries: [
        { date: '11-01', sub: '日程与安排', type: '计划', text: '每天 09:00 生成 AI HOT 日报晨报仪表盘，单文件 HTML、北京时间。' },
        { date: '10-27', sub: '消费与记账', type: '事实', text: 'opencode 套餐有 100 美元 DS 额度，联网搜索优先用本地 vds 的 key。' },
        { date: '10-22', sub: '健康与运动', type: '偏好', text: '长时间改代码时每小时起来走一圈。' }
      ]
    },
    {
      name: '其他', count: 31,
      subs: ['未细分', '待复审'],
      entries: [
        { date: '11-04', sub: '未细分', type: '待办', text: '几条短句还挂不上类目，等下次做梦模式复审时归位。' },
        { date: '10-31', sub: '待复审', type: '待办', text: '「其他」占比超过 15% 说明词表覆盖不足，目前 2.4%，尚健康。' }
      ]
    }
  ]

  /* 检索命中：keywords 用来做本地假过滤；text 里可高亮 */
  var HITS = [
    {
      date: '2026-11-04', source: '冷库 · 款目', type: '决策', score: 0.91,
      keywords: ['流云太极', '无极', 'mod', '逸剑风云决', '每回合'],
      text: '《逸剑风云决》MOD：目标是让流云太极每回合额外获得 1 层无极；先核实原始实现时点，再沿用既有武功逻辑挂接修改。',
      ref: 'cold_vault/2026-11-04.md#段落 12'
    },
    {
      date: '2026-11-05', source: '知识库 · 款目', type: '事实', score: 0.86,
      keywords: ['LibMem', 'v1.3', '记忆', 'libmem', '内核', '链路'],
      text: 'LibMem v1.3 的链路是冷库 → 温提炼 → 双门检索 → 编目；界面只呈现状态，不负责链路本身。',
      ref: 'kb_docs/libmem-架构.md#链路'
    },
    {
      date: '2026-10-27', source: '冷库 · 款目', type: '事实', score: 0.78,
      keywords: ['联网', '搜索', '额度', 'ds', 'vds', 'key'],
      text: '关于联网搜索与 DS 额度：可以调本地 vds 的 key 做搜索；opencode 套餐有价值 100 美元的 DS 额度。',
      ref: 'cold_vault/2026-10-27.md#段落 3'
    },
    {
      date: '2026-11-05', source: '冷库 · 款目', type: '数据', score: 0.72,
      keywords: ['检索', '速度', '上次', '测试', '耗时', 'ms'],
      text: '测试记忆系统检索速度：嵌入 78 ms、重排 19 ms，端到端 84 ms；护栏保证模型不可用时也不返回空。',
      ref: 'cold_vault/2026-11-05.md#段落 8'
    }
  ]

  global.LIBMEM_MOCK = {
    MODES: MODES,
    CATEGORIES: CATEGORIES,
    HITS: HITS,
    TOTAL: 1284
  }
})(window)
