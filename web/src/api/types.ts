/**
 * 接口返回类型 —— 与 `docs/server-接口契约.md` 保持一致。
 *
 * 为什么手写而不是从 OpenAPI 生成：Server 目前没有导出 OpenAPI schema，
 * 而这里只有几个形状。等接口稳定后再考虑 `openapi-typescript` 自动生成。
 */

/** `status` 的三个取值，含义见契约 §`GET /api/problems`。 */
export type ProblemStatus = 'upcoming' | 'ongoing' | 'ended';

/** 题目列表里的一项（`GET /api/problems` 的 `items[]`）。 */
export type ProblemSummary = {
    id: string;
    title: string;
    status: ProblemStatus;
    startsAt: string;
    endsAt: string;
};

/** `GET /api/problems` 的响应体。 */
export type ProblemListResponse = {
    items: ProblemSummary[];
};