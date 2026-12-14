/**
 * 我在某条赛道上的当前提交（`GET .../mysubmission`）。
 *
 * 后四个字段是 2026-11-25 加的，见 `internal/04-前端/接口变更-前端清单.md` §3.2。
 *
 * **`modelBytes` 是模型本身多大，不是这条提交扣了多少配额。**
 * 不带文件重新提交时，模型是沿用的、大小不变，但那一列的扣费是 0。
 * 2026-11-26 之前这里返回的是扣费，页面因此显示「当前模型 0.0 MiB」。
 * 扣费仍留在 `submissions.model_bytes`，配额求和用它，但它不是
 * 「我的模型多大」的答案。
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

/** 我在这条赛道上的提交：`MySubmission` 的元数据加上模型和配额。 */
export type SubmissionMeta = {
    id: number;
    submittedAt: string;
    sizeBytes: number;
    frozen: boolean;
    codeHash: string;
    language: string;
} & Pick<MySubmission,
    'modelBytes' | 'modelHash' | 'quotaUsedBytes' | 'quotaTotalBytes'>;

/** 一次匹配（`GET .../match`）。 */
export type Match = {
    id: number,
    status: string,
    queuedAt: string,
    startedAt: string | null,
    gamesCompleted: number,
    gamesTarget: number,
};

/** 对局流里的一行（`GET .../games`）。 */
export type Game = {
    recordId: number,
    track: string,
    finishedAt: string,
    playerA: string,
    playerB: string,
    codeHashA: string,
    codeHashB: string,
    languageA: string,
    languageB: string,
    submissionA: string,
    submissionB: string,
    result: string,
    ratingABefore: number,
    ratingAAfter: number,
    ratingBBefore: number,
    ratingBAfter: number,
};

/** 榜单上的一行（`GET .../ladder` 的 `items[]`）。 */
export type LadderItem = {
    rank: number,
    username: string,
    rating: number,
    wins: number,
    losses: number,
    draws: number,
    gamesPlayed:number,
    lastSubmitAt: string,
    lastGameAt: string,
    current: {
        codeHash: string,
        language: string,
        wins: number,
        draws: number,
        losses: number,
        submissionId: number,
        submittedAt: string,
    }
};

/** 一条赛道的榜单。 */
export type Ladder = {
    status: string,
    items: LadderItem[]
};

/** 题目页轮询回来的数据；每个标签页只填自己需要的那几项。 */
export type Live = {
    games?: { items: Game[] },
    submission?: SubmissionMeta | null,
    match?: Match | null,
    /** `/ladder`：赛道结束后是冻结快照，否则是实时榜。 */
    ladder?: Ladder | null,
    /** `/ladder/live`：永远实时重算的那份（L47）。Final 栏出现后用它填 Ladder 栏。 */
    ladderLive?: Ladder | null
};

/** 提交失败时 action 返回的形状（服务端的 `{"error": {...}}` 原样带上）。 */
export type SubmitError = { error: { code?: string, message?: string } };

/** 表单动作的返回值（`actions.ts`）。 */
export type ActionResult =
    | { type: 'submit', track: string, data: SubmissionReceipt | SubmitError }
    | { type: 'match', data: { match: Match } }
    | null;

/** `PUT .../mysubmission` 成功时的回执：`MySubmission` 再加两个字段。
 *
 * 一处例外：回执的 `modelBytes` 是**这次扣了多少配额**（沿用上一次模型时为
 * 0），而 `MySubmission` 的是模型本身多大。回执随后会被 `/mysubmission`
 * 覆盖，所以页面上看到的最终是后者。
 */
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
