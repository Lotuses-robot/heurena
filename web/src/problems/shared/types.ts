/**
 * 接口返回类型 —— 与 `docs/server-接口契约.md` 保持一致。
 *
 * 为什么手写而不是从 OpenAPI 生成：Server 目前没有导出 OpenAPI schema，
 * 而这里只有几个形状。等接口稳定后再考虑 `openapi-typescript` 自动生成。
 */

/**
 * 题型。`GET /api/problem` 的每一项都带它，前端靠它决定渲染哪套界面
 * （`server/src/heurena_server/core/api.py` 的 `list_problems` / `get_problem`）。
 *
 * `versus` 是有对手、有 Elo 的对战题；`engineering` 是提交即评测、按固定
 * 实例集打分、没有对手的工程题（`docs/api.md` §6）。
 */
export type ProblemKind = 'versus' | 'engineering';

/**
 * `status` 的取值，含义见契约 §`GET /api/problem`。
 *
 * **2026-11-29 从三个变四个**：加了 `ending`（截止时间已过、系统测试还在跑）。
 * 对战题的 `ending` 只存在一瞬（冻结是同步的），工程题可能持续几小时。
 * 旧代码里按三值写的分支不会认它——**按 `ongoing` 的重量渲染它**，并说明
 * 结果还没定（`docs/api.md` §2：「一个还没处理 ending 的客户端应该按
 * ongoing 渲染」）。新增分支时记得它是「比赛结束但结果未定」。
 */
export type ProblemStatus = 'upcoming' | 'ongoing' | 'ending' | 'ended';

/** 题目列表里的一项（`GET /api/problem` 的 `items[]`）。 */
export type ProblemSummary = {
    id: string;
    /** 题型。响应里一直有它，只是旧类型没声明（`docs/api.md`「给前端的三处必改」①）。 */
    kind: ProblemKind;
    title: string;
    status: ProblemStatus;
    startsAt: string;
    endsAt: string;
};

/**
 * `GET /api/problem/{id}` 的响应体（`server/.../core/api.py` 的 `get_problem`，
 * 外加 `server/.../api/app.py` 补上的 `languages`）。
 *
 * 对所有人字节相同（L53）：没有「我的」字段，那些各有各的端点。
 */
export type ProblemDetail = ProblemSummary & {
    tracks: Track[];
    /** 题面的原始 Markdown，前端自己渲染。 */
    statement: string;
    /** 可提交的语言，从 versus 的语言规则取，所有题型共用一张表。 */
    languages?: string[];
};

/** `GET /api/problem` 的响应体。 */
export type ProblemListResponse = {
    items: ProblemSummary[];
};

/**
 * 题目详情里的一条赛道（`GET /api/problem/{id}` 的 `tracks[]`）。
 *
 * `id` 是稳定的短标识（`ai` / `main`），用它拼 URL；`name` 是给人看的
 * （「AI 赛道」），只用来显示。现有代码里两者混用过，新代码一律分开。
 */
export type Track = {
    id: string;
    name: string;
};
