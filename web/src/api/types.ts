/**
 * 接口返回类型 —— 与 `docs/server-接口契约.md` 保持一致。
 *
 * 为什么手写而不是从 OpenAPI 生成：Server 目前没有导出 OpenAPI schema，
 * 而这里只有几个形状。等接口稳定后再考虑 `openapi-typescript` 自动生成。
 */

/** `status` 的三个取值，含义见契约 §`GET /api/problem`。 */
export type ProblemStatus = 'upcoming' | 'ongoing' | 'ended';

/** 题目列表里的一项（`GET /api/problem` 的 `items[]`）。 */
export type ProblemSummary = {
    id: string;
    title: string;
    status: ProblemStatus;
    startsAt: string;
    endsAt: string;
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

/**
 * 我在某条赛道上的当前提交（`GET .../mysubmission`）。
 *
 * 后四个字段是 2026-11-25 加的，见 `docs/04-前端/接口变更-前端清单.md` §3.2。
 *
 * **`modelBytes` 是「这条提交为上传扣了多少配额」，不是模型本身多大。**
 * 不带文件重新提交时它等于 0，而模型是沿用的——这是最容易读错的一列。
 * 模型真实大小在 `SubmissionDetail.modelBytes`（另一张表），要另取一次。
 */
export type MySubmission = {
    id: number;
    codeHash: string;
    submittedAt: string;
    sizeBytes: number;
    language: string;
    frozen: boolean;
    modelBytes: number;
    modelHash: string | null;
    quotaUsedBytes: number;
    quotaTotalBytes: number;
};

/** `PUT .../mysubmission` 成功时的回执：`MySubmission` 再加两个字段。 */
export type SubmissionReceipt = MySubmission & {
    track: string;
    /** 被这次提交顶掉的旧提交；第一次提交为 null。 */
    replacedId: number | null;
};

/**
 * 一条提交的完整公开记录（`GET .../submission/{id}`）。
 *
 * 公开接口：**只给模型的大小和哈希，不给内容**（清单 §3.3）。
 * 这里的 `modelBytes` 是 `models.size_bytes`，也就是模型真实大小。
 */
export type SubmissionDetail = {
    submissionId: number;
    username: string;
    track: string;
    codeHash: string;
    sizeBytes: number;
    language: string;
    submittedAt: string;
    isActive: boolean;
    frozen: boolean;
    modelBytes: number;
    modelHash: string | null;
    games: number;
    outcomes: {
        win: number;
        loss: number;
        draw: number;
        violation: number;
        no_contest: number;
    };
    tags: Record<string, number>;
    firstGameAt: string | null;
    lastGameAt: string | null;
    gamesOnRecord: number;
    /** 只有作者本人请求时才返回。 */
    code?: string;
};

/**
 * 一局的结果，**从这份历史的主角的视角**（`win` 是他赢了）。
 *
 * 和 `/games` 的中立 `a_win` / `b_win` 不同：时间线只有一个主角，
 * 所以服务端直接翻译好了（`versus/store.py` 的 `_OWN_RESULT`）。
 * 服务端的兜底值 `unknown` 不在契约里，但类型上留一条出口，
 * 免得以后加结局时前端把它当成 `win`。
 */
export type OwnResult = 'win' | 'loss' | 'draw' | 'violation' | 'no_contest' | 'unknown';

/** 时间线里的「交了一次代码」。 */
export type HistorySubmitEvent = {
    type: 'submit';
    at: string;
    submissionId: number;
    codeHash: string;
    sizeBytes: number;
    language: string;
};

/** 时间线里的「打了一局」。 */
export type HistoryGameEvent = {
    type: 'game';
    at: string;
    recordId: number;
    result: OwnResult;
    /**
     * 结算前后的 Elo。**违规判负的对局是 null**：服务端不结算它（L24），
     * 画图时要跳过，不能当成 0（那会伪造一次暴跌）。
     * 历史数据也可能缺这两个字段。
     */
    ratingBefore: number | null;
    ratingAfter: number | null;
    submissionId: number | null;
    codeHash?: string;
    language?: string;
};

/** `GET .../tracks/{track}/history?by=<username>` 的响应体。 */
export type HistoryResponse = {
    /** 按时间排好序：同一秒内提交排在対局前面。 */
    items: (HistorySubmitEvent | HistoryGameEvent)[];
    /** `items.length`，服务端顺手给的。 */
    total: number;
};