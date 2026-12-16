// ── 工程题（kind = "engineering"）────────────────────────────────────────────
//
// 形状逐字段核对自 `server/src/heurena_server/engineering/api.py`
// （2026-11-29），接口说明在 `docs/api.md` §6 与「给前端的三处必改」。
// 工程题没有对手、没有 rating：提交一次代码，服务端按固定的实例列表逐例
// 打分，总分就是每例分数之和，榜单按总分排名（`docs/api.md` §6）。
//
// **同一组路径，两种语义。** `mysubmission` / `ladder` 的 URL 和对战题
// 完全相同，服务端按 `problems.kind` 分流（`engineering/routes.py` 顶部的
// 长注释）。所以前端也共用那三个 client 方法，只有工程题独有的四个端点
// 才有独立方法。

import type { ProblemStatus } from '../shared/types.js';

/** 一份提交的状态。`compile_failed` 与 `evaluation_failed` 都不进榜、不参与系统测试（X16/X25）。 */
export type EngineeringSubmissionStatus =
    | 'evaluating'
    | 'done'
    | 'compile_failed'
    | 'evaluation_failed';

export function statusLabel(status: EngineeringSubmissionStatus): string {
    return status === 'evaluation_failed' ? '评测失败' : status;
}

export function verdictLabel(verdict: EngineeringCase['verdict']): string {
    return verdict === 'evaluation_failed' ? '评测失败' : verdict;
}

/**
 * 系统测试（赛后重测）的状态。只有「当前提交」（榜单用的那一份）上非 null。
 *
 * `null` = 这份不是当前提交，或者（是当前提交但）没资格重测：编译失败，
 * 或截止后才提交（X19）。四种状态的含义见 `docs/api.md` §6 的 `…/systemtest`。
 */
export type EngineeringSystemTestStatus = 'pending' | 'running' | 'done';

/**
 * 我的工程题提交（`GET/PUT .../mysubmission`，`GET .../submissions` 的
 * `items[]`，`POST/PUT` 回的也是它）。字段来自 `_submission_payload`。
 *
 * **`score` 在 `evaluating` 时是部分和**——只在这条提交的详情里出现，
 * 不进榜（`docs/api.md` §3、contract §二）。所以页面只在「我的提交」里
 * 显示它，并说明是部分分。
 */
export type EngineeringSubmission = {
    id: number;
    codeHash: string;
    submittedAt: string;
    sizeBytes: number;
    language: string;
    status: EngineeringSubmissionStatus;
    /** 已完成各例分数之和；`evaluating` 时是部分和。 */
    score: number;
    casesTotal: number;
    casesDone: number;
    casesFailed: number;
    systemTest: EngineeringSystemTestStatus | null;
    systemTestScore: number | null;
    /** 是否是榜单用的那一份（每个玩家恰好一行 true）。 */
    isCurrent: boolean;
};

/** `GET .../submissions` 的响应体：我的全部提交，新的在前，不分页。 */
export type EngineeringSubmissionList = {
    items: EngineeringSubmission[];
};

/**
 * 一例的结果（`GET .../submission/{sid}` 的 `cases[]`）。
 *
 * `index` 是唯一可信的顺序：**评测中是不完整、无序的**（`docs/api.md` §6），
 * 客户端按 `index` 排序后再显示。
 * `verdict`：`ok` 跑出了结果；`failed` 跑了但没产出可用的结果，分数恒为 0；
 * `evaluation_failed` 是平台或题包故障，分数恒为 0 且不计为选手失败。
 */
export type EngineeringCase = {
    index: number;
    verdict: 'ok' | 'failed' | 'evaluation_failed';
    score: number;
};

/**
 * 一份提交攒下的题包词表计数（`GET .../submission/{sid}` 的 `tags`）。
 *
 * **两个块，按批次分开**：`contest` 是赛中那批实例，`system` 是赛后重测那批。
 * 两批的实例不同，加起来就没有意义了——服务端也不给合计。没跑到那一块时是
 * 空对象；题包声明了 `statsTags` 时，声明过的词在两块里都出现（含 0）。
 *
 * **公开**：和榜单上的 `casesFailed` 同级，是整份提交的一个汇总数字。逐例
 * 结果仍然只有作者拿得到（X24）。
 */
export type EngineeringTags = {
    contest: Record<string, number>;
    system: Record<string, number>;
};

/**
 * 一份提交的详情（`GET .../submission/{sid}`）。
 *
 * **只有作者本人**能拿到 `cases`、真正的 `compileError` 和源码 `code`（X24）：
 * 逐例分数是「哪类输入没跑对」的梯度信息，编译器报错会引用源码。非作者
 * 拿到的 `compileError` 是 null、`cases` 和 `code` 直接不存在——页面按
 * 「有没有这个字段」分支。
 */
export type EngineeringSubmissionDetail = EngineeringSubmission & {
    username: string;
    /** 原始编译器输出（≤4 KiB），只在 `status === 'compile_failed'` 且是作者时非 null。 */
    compileError: string | null;
    /** 提交时的源码原文，**仅作者可见**，与 `cases`、`compileError` 同一判定。 */
    code?: string;
    /** 仅作者可见；评测中可能缺例、乱序。 */
    cases?: EngineeringCase[];
    /** 题包词表的计数，**所有访客都有**（含匿名）。 */
    tags: EngineeringTags;
};

/**
 * 工程题榜单的一行（`GET .../ladder` 和 `.../ladder/final` 的行形状相同，
 * 见 `engineering/api.py` 的 `_ladder_items`）。
 *
 * 两处 `casesFailed` 含义不同：实时榜是赛中评测失败的例数，final 榜是系统
 * 测试失败的例数——各自都是「这张榜计分的那些例里错了几例」。
 */
export type EngineeringLadderRow = {
    rank: number;
    username: string;
    score: number;
    submissionId: number;
    submittedAt: string;
    language: string;
    codeHash: string;
    casesFailed: number;
};

/** 我在这张榜上的位置；匿名或没上榜时为 null。 */
export type EngineeringLadderMe = {
    rank: number;
    score: number;
};

/**
 * 实时榜（`GET .../ladder`）。`status` 是赛道的阶段（四值，见 `ProblemStatus`）。
 *
 * `ended` 只表示这张榜冻结了——**行里仍是赛中分数**，系统测试后的最终榜
 * 在 `.../ladder/final`（`engineering/api.py` 的 `ladder` 文档字符串）。
 */
export type EngineeringLadder = {
    status: ProblemStatus;
    items: EngineeringLadderRow[];
    me: EngineeringLadderMe | null;
};

/**
 * final 榜（`GET .../ladder/final`）。三种形状：
 *
 * - `absent`：题包没声明系统测试，实时榜就是最终榜（X23）——没有 `items`；
 * - `pending`：还没跑完（没到 `endsAt`，或重测中）——`items` 是空数组；
 * - `done`：冻结的最终榜，行形状和实时榜一样。
 */
export type EngineeringFinalLadder =
    | { status: 'absent' }
    | { status: 'pending'; items: EngineeringLadderRow[] }
    | { status: 'done'; items: EngineeringLadderRow[]; me: EngineeringLadderMe | null };

/**
 * 系统测试进度（`GET .../systemtest`）。
 *
 * `absent` 时只有 `status`；其余三态带进度。`submissions.running` 在服务端
 * 是 `running + pending` 的和（`engineering/api.py` 的 `system_test_status`），
 * 也就是「还没出结果、正在处理」的提交数。
 */
export type SystemTestProgress =
    | { status: 'absent' }
    | {
        status: 'scheduled' | 'running' | 'done';
        /** `systemTest.seeds.length`：每份提交重测多少例。 */
        cases: number;
        submissions: { total: number; done: number; running: number };
        startedAt: string | null;
        finishedAt: string | null;
    };

/**
 * `PUT .../mysubmission` 在工程题上的成功回执：和 `GET .../mysubmission`
 * 同形，`status` 为 `evaluating`（`docs/api.md` §3），所以直接复用
 * `EngineeringSubmission`，不起别名。
 *
 * **注意状态码是 201，不是对战题的 200**；客户端按 `res.ok` 判成败，
 * 不写死状态码。
 */

/**
 * `409 evaluation_in_progress` 时服务端塞在 **`error` 里**的额外字段
 * （`engineering/routes.py` 的 PUT，`docs/api.md` §3）。
 *
 * 和其它错误体比，它多两个键——**位置在 `error` 内部，不是顶层**。
 * 注意 `engineering/api.py` 的 `submit` 实际只放了 `submissionId` 和
 * `casesDone`；`casesTotal` 在契约示例里有、代码里没有，所以这里标成可选，
 * 页面拿不到就只说已完成多少。
 */
export type EngineeringSubmitError = {
    error: {
        code: string;
        message?: string;
        submissionId?: number;
        casesDone?: number;
        casesTotal?: number;
    };
};
