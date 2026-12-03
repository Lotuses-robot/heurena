import { Form, Link, useActionData, useLoaderData, useNavigate, useParams } from "react-router";
import { useEffect, useState, type ReactElement } from "react";
import MarkdownView from "../../ui/MarkdownView";
import { TableRow } from "../../ui/TableRow";
import { ResourcesTable } from "../../ui/ResourcesTable";
import { api } from "../../api/client";
import { formatBytes } from "../../lib/format";
import type {
    EngineeringFinalLadder,
    EngineeringLadder,
    EngineeringLadderRow,
    EngineeringSubmission,
    EngineeringSubmissionList,
    SystemTestProgress,
} from "./types";
import type { ProblemDetail } from "../shared/types";
import { CODE_MAX_BYTES } from "../shared/constants";
import { isEngineeringSubmitError, type EngineeringActionResult } from "./actions";

/**
 * 工程题页面：`/problem/:id/:track`，题目 `kind === 'engineering'` 时由
 * `ProblemPage` 渲染这一个。
 *
 * 和对战题的题目页是两个页面，**不是同一个组件里的 if**：两者共用题面、
 * 赛道和阶段，剩下的全不一样——没有对手、没有匹配、没有 Elo、没有对局流，
 * 提交不是「替换」而是「追加并评测」，右栏读的是另一组端点。塞进一个分支，
 * 会让 `Problem.tsx` 里每一段都要先问「这是哪种题」。
 *
 * 布局仍是全站的两栏：左读右操作（风格约定 §1.5）。描述面板左边题面、
 * 右边「我的提交 / 提交 / 历史」；榜单面板是全宽表格。
 */

/** 评测中每 5 秒刷新一次；和 versus 的题目页同一个节拍。 */
const POLL_MS = 5000;

/**
 * 面板按钮。
 *
 * **栏的集合固定，不随登录态和比赛阶段变。** `Submissions` 匿名也显示，
 * 栏内说「登录后可见」；`Final` 同样常驻——没有最终榜时那一栏说一句，顺带
 * 报系统测试的进度，而不是让标签在某个时刻凭空出现。
 *
 * **系统测试不单开一栏。** 它只在 Final 里有意义：说的就是「最终榜为什么
 * 还没有」。单开一栏等于把同一件事说两遍，而且题包没声明 `systemTest` 时
 * 那栏永远是空的。
 */
const PAGES = ['Description', 'Ladder', 'Submissions', 'Final'];

/** loader 给出的、页面首屏就有的东西；之后不再变。 */
type LoaderData = {
    user: null | { id: number, username: string, isAdmin: boolean };
    problem: ProblemDetail;
    track: string;
    /** 题目声明的资源文件。`loadProblem` 把 `/resources` 的响应展开，所以
     *  这里直接是数组（不是 `{files: [...]}`）；未登录时 undefined。 */
    files?: { name: string, sizeBytes: number }[];
};

/** 轮询来的数据，整份替换。请求失败的那一项是 `null`。 */
type EngineeringLive = {
    /** 榜单用的那一份（最后一次非编译失败的提交）；404 或未登录时 null。 */
    my: EngineeringSubmission | null;
    /** 我的全部提交，新的在前。未登录时为空数组。 */
    submissions: EngineeringSubmission[];
    ladder: EngineeringLadder | null;
    final: EngineeringFinalLadder | null;
    systemTest: SystemTestProgress | null;
};

const EMPTY_LIVE: EngineeringLive = { my: null, submissions: [], ladder: null, final: null, systemTest: null };

/**
 * 取一轮数据。
 *
 * **失败的单个请求归一成 `null`，不让整页跟着空。** `/mysubmission` 的
 * 404 是「还没提交过」，不是错误；未登录时 `/submissions` 是 401。两件事
 * 都只该让对应的那一块显示空态，不该把榜单也一起清掉。
 *
 * 榜单相关的端点只在榜单面板取——和 versus 的 `upgradeLive` 按面板分支是
 * 同一个理由：描述面板不需要榜，评测中的每 5 秒轮询也就不必去问。
 *
 * **Final 栏要两样：final 榜和系统测试进度。** 最终榜是由系统测试的分数
 * 排出来的（`docs/api.md` §7），榜还没出时，那栏里唯一能说的就是系统测试
 * 现在到哪一步了。两样一起取，一个响应决定那一栏画表还是画进度。
 *
 * **按面板名分支，不按下标。** 下标会随栏的顺序漂移；用名字判断，调整栏的
 * 顺序不用回头改这里。
 *
 * `loggedIn` 是硬条件：`/mysubmission` 和 `/submissions` 都要求会话
 * （`docs/api.md` §3 标 login），匿名时服务端只会回 401。
 */
async function loadLive(id: string, track: string, loggedIn: boolean, tab: string): Promise<EngineeringLive> {
    const get = async <T,>(res: Promise<Response>): Promise<T | null> => {
        try {
            const r = await res;
            return r.ok ? await r.json() as T : null;
        } catch {
            return null;
        }
    };
    const board = tab === 'Ladder' || tab === 'Final';
    const [my, submissions, ladder, final, systemTest] = await Promise.all([
        loggedIn ? get<EngineeringSubmission>(api.problems_id_tracks_id_mysubmission(id, track)) : null,
        loggedIn ? get<EngineeringSubmissionList>(api.problems_id_tracks_id_submissions(id, track)) : null,
        board ? get<EngineeringLadder>(api.problems_id_tracks_id_ladder(id, track)) : null,
        board ? get<EngineeringFinalLadder>(api.problems_id_tracks_id_ladder_final(id, track)) : null,
        tab === 'Final' ? get<SystemTestProgress>(api.problems_id_tracks_id_systemtest(id, track)) : null,
    ]);
    return {
        my,
        submissions: submissions?.items ?? [],
        ladder,
        final,
        systemTest,
    };
}

/**
 * 现在还有东西在评测吗？
 *
 * 两个来源都要看：`/mysubmission` 是「榜单上那一份」，而正在评测的那份
 * 还不可能是它——榜单不收 `evaluating`（X49）。一份已完成、一份刚提交时，
 * 只有历史能告诉我们「还有东西在跑」。
 *
 * 轮询**只为这一个状态服务**。分数一旦落定就不会自己变；榜单不自动刷新，
 * 因为榜是别人的数据，不因你看它就变（风格约定 §1.7）。这里轮询的是
 * 「我刚交的那份」，它确实在变。
 */
function isEvaluating(live: EngineeringLive): boolean {
    return live.my?.status === 'evaluating'
        || live.submissions.some(s => s.status === 'evaluating');
}

function when(iso: string): string {
    return new Date(iso).toLocaleString();
}

/** 分数带千分位：工程题的总分是六到八位数，读起来先看位数。 */
function score(n: number): string {
    return n.toLocaleString();
}

// ── Description ─────────────────────────────────────────────────────────────

/**
 * 我的提交（榜单用的那一份）。
 *
 * 没有时只说一句中文（风格约定 §2.1：解释状态、告诉人该干什么的句子用
 * 中文），不做成禁用按钮——没有按钮可点，那就是噪音。
 *
 * `Status` 那一格链到详情页：这是这张小表里唯一能点去「更多」的地方，
 * 而逐例结果和编译错误都在详情页上。
 */
function MySubmissionPanel({ id, track, live }: { id: string, track: string, live: EngineeringLive }) {
    const my = live.my;
    if (!my) {
        return <p>No Submission</p>;
    }
    // 评测中的分数是部分和：这是唯一看得到它的地方，不说清楚会让人以为
    // 那就是最终分（`docs/api.md` §3：部分和「只在这里出现，不进榜」）。
    //
    // 那三个点原本是 `setDot(dot % 3 + 1)` 写在渲染里的，`dot` 永远不收敛，
    // React 会抛 Too many re-renders。动画交给 CSS（`main.css` 的
    // `.evaluating-dots`），组件这边只有静态的三个点。
    const partial = my.status === 'evaluating';

    return (
        <table>
            <tbody>
                <TableRow a='Status' b={
                    <Link to={`/problem/${id}/${track}/submission/${my.id}`}>{my.status}</Link>
                } />
                <TableRow a='Score' b={
                    <>
                        {score(my.score)}
                        {partial && <span className="muted evaluating-dots">{'...'}</span>}
                    </>
                } />
                <TableRow a='Cases' b={`${my.casesDone} / ${my.casesTotal}`} />
                <TableRow a='Submitted' b={when(my.submittedAt)} />
                <TableRow a='Language' b={my.language} />
                <TableRow a='Hash' b={my.codeHash.substring(0, 7)} />
                {/* 只有「当前提交」才可能带系统测试状态，其余是 null，不显示。 */}
                {my.systemTest !== null && (
                    <TableRow a='System test' b={my.systemTest} />
                )}
                {my.systemTestScore !== null && (
                    <TableRow a='System test score' b={score(my.systemTestScore)} />
                )}
            </tbody>
        </table>
    );
}

/**
 * 把服务端的错误码翻成一句能照着做的中文。
 *
 * 每个句子都直接说「现在能做什么」：表单里没有禁用的按钮替它挡（提交
 * 按钮只在本地能判断的情况下禁用），错误就写在它上面（风格约定 §1.7
 * 「错误就地显示」）。
 *
 * `casesTotal` 在服务端的 409 里很可能没有——`engineering/api.py` 的
 * `submit` 只放了 `submissionId` 和 `casesDone`（契约示例里的 `casesTotal`
 * 没实现）。所以进度句子按「有分母就带上、没有就只说已完成」写，不编数。
 */
function errorText(code: string | undefined, e: { casesDone?: number, casesTotal?: number }): string {
    switch (code) {
        case 'evaluation_in_progress': {
            const progress = typeof e.casesDone === 'number'
                ? (typeof e.casesTotal === 'number'
                    ? `（已完成 ${e.casesDone} / ${e.casesTotal} 例）`
                    : `（已完成 ${e.casesDone} 例）`)
                : '';
            return `上一份提交还在评测中${progress}，等它出结果后再提交。`;
        }
        case 'code_unchanged':
            return '代码没有变化。';
        case 'unknown_language':
            return '不支持这种语言。可选：python、cpp、c。';
        case 'model_not_supported':
            return '工程题不接受模型文件，这个表单不会发送模型。';
        case 'code_empty':
            return '代码不能为空。';
        case 'code_too_large':
            return '代码超过 256 KiB 上限。';
        case 'problem_not_started':
            return '题目还没开始，开始后才能提交。';
        case 'unauthenticated':
            return '登录状态已失效，请重新登录再提交。';
        default:
            return '提交失败，请稍后重试。';
    }
}

/**
 * 提交表单：语言下拉框 + 代码框 + 提交按钮。
 *
 * 比对战题的 `SubmitRouter` 少三样，都是有意的：
 * - **没有文件输入**：工程题拒绝 `model`（X10）；
 * - **没有配额条**：配额是模型带来的，工程题没有模型；
 * - **提交成功后不清空代码框**：服务端不返回源码（`docs/api.md`「给前端
 *   的三处必改」③），编辑器的副本只在页面状态里，清掉就真没了。
 *
 * 按钮文案用英文 `Submit`：风格约定 §2.1 把「表单按钮」归给英文；「提交！」
 * 是 versus 的历史写法（「带语气的动作」），不是规则。错误提示是成句，
 * 用中文（§2.1「解释当下状态、告诉人该干什么」）。
 */
function SubmitForm({ actionData, track, languages }: {
    actionData: EngineeringActionResult;
    track: string;
    languages: string[];
}) {
    const [code, setCode] = useState('');
    const [language, setLanguage] = useState(languages[0] ?? 'python');

    // 字节数按 UTF-8 算：`maxLength` 数字符（UTF-16 码元），服务端限的是
    // 字节，中文一个字算 3 字节——和 versus 的表单是同一个坑。
    const codeBytes = new TextEncoder().encode(code).length;
    const tooLarge = codeBytes > CODE_MAX_BYTES;

    // 回执只在它自己那条赛道上有效——和服务端对战题页面同样的理由：切了
    // 赛道还显示上一条的结果，就是把 A 赛道的事说成 B 赛道的。
    const onThisTrack = actionData?.type === 'submit' && actionData.track === track;
    const raw = onThisTrack ? actionData.data : null;
    const error = raw && isEngineeringSubmitError(raw) ? raw.error : null;
    const receipt = raw && !isEngineeringSubmitError(raw) ? raw : null;

    return (
        <Form method="post" action=".">
            <input type='hidden' name='track' value={track} />
            <select
                name='language'
                value={language}
                onChange={e => setLanguage(e.target.value)}
            >
                {languages.map(e => (<option key={e} value={e}>{e}</option>))}
            </select>
            <textarea
                style={{ height: '256px' }}
                name='code'
                value={code}
                onChange={e => setCode(e.target.value)}
                placeholder='Put your code here...'
                required
            ></textarea>
            <div className={`code-size${tooLarge ? ' code-size--warn' : ''}`}>
                代码 {formatBytes(codeBytes)} / {formatBytes(CODE_MAX_BYTES)}
                {tooLarge && <b> —— 超过上限，提交会被拒绝</b>}
            </div>
            {error && <p className="error-text">{errorText(error.code, error)}</p>}
            {receipt && <p className="muted">已提交，编号 {receipt.id}。</p>}
            <button disabled={tooLarge || code === ''}>Submit</button>
        </Form>
    );
}

// ── Ladder ──────────────────────────────────────────────────────────────────

/**
 * 一张榜。实时榜和 final 榜**共用这一个组件**——契约说两张榜的行形状相同
 * （`docs/api.md` §6：「同一组件渲染，但数字来自不同评测批次」），写两份
 * 迟早会分叉。
 *
 * 「我」那一行的判断用**用户名**，不是 `me.rank`：并列同名次（1、1、3），
 * 按名次找会把同分的另一个人也加粗。`me` 只用来确认我确实在榜上。
 */
function EngineeringLadderTable({ id, track, rows, me, myName }: {
    id: string;
    track: string;
    rows: EngineeringLadderRow[];
    me: { rank: number } | null;
    myName: string | undefined;
}) {
    const elements: ReactElement[] = rows.map(row => {
        const mine = me !== null && myName !== undefined && row.username === myName;
        // 整行加粗：颜色只给数据和状态（§1.4），「这一行是你」不是数据，
        // 用字重表达最省，也不引入新的类（versus 的 `LayoutMe` 同理）。
        const cell = (v: string | ReactElement) => <th>{mine ? <b>{v}</b> : v}</th>;
        return (
            <tr key={row.submissionId}>
                {cell(String(row.rank))}
                {cell(row.username)}
                {cell(score(row.score))}
                {cell(String(row.casesFailed))}
                {cell(row.language)}
                {cell(
                    <Link to={`/problem/${id}/${track}/submission/${row.submissionId}`}>
                        {`${row.language}-${row.codeHash.substring(0, 7)}`}
                    </Link>
                )}
                {cell(when(row.submittedAt))}
            </tr>
        );
    });
    return (
        <div className="div-table">
            <table>
                <thead>
                    <tr>
                        <th>Rank</th>
                        <th>Name</th>
                        <th>Score</th>
                        <th>Cases Failed</th>
                        <th>Language</th>
                        <th>Code</th>
                        <th>Submitted</th>
                    </tr>
                </thead>
                <tbody>{elements}</tbody>
            </table>
        </div>
    );
}

/**
 * final 榜还没有时，说清楚为什么没有。**这是 Final 栏唯一的补充说明，
 * 系统测试不单开一栏**：它的全部意义就是回答「最终榜怎么还没出」。
 *
 * 三件事按信息量从少到多：
 * - 赛前 / 赛中：系统测试还没开始，最终榜当然没有——一句话，不报进度；
 * - 赛后、正在重测：报 `done / total`，这是唯一会随时间变的数字；
 * - 题包没声明 `systemTest`：永远不会有最终榜，实时榜就是最终结果。
 *
 * **按题目阶段判断，不按 `systemTest.status`。** 服务端 `_system_test_phase`
 * 在状态行还不存在时直接答 `scheduled`，不看时钟（`engineering/api.py`），
 * 所以一道 2027 年才结束的题也会说自己是 `scheduled`——照字面念就是假的。
 *
 * 进度是四五个数字，进表格；`submissions.running` 在服务端是
 * `running + pending` 的和（`store.system_test_counts`），意思是「还没出
 * 结果、正在处理」，不是并发数。
 */
function FinalPending({ progress, phase }: { progress: SystemTestProgress | null, phase: string }) {
    const over = phase === 'ending' || phase === 'ended';
    if (progress === null) {
        return <p className="center muted">暂时无 Final 榜单</p>;
    }
    if (progress.status === 'absent') {
        return <p className="center muted">这道题没有系统测试，赛中成绩即最终成绩。</p>;
    }
    if (!over) {
        return (
            <>
                <p className="center muted">暂时无 Final 榜单</p>
                <p className="center muted">比赛结束后开始系统测试</p>
            </>
        );
    }
    const s = progress.submissions;
    return (
        <div className="container">
            <p className="center muted">
                {progress.status === 'done' ? '系统测试已结束' : '系统测试进行中'}
                {`：${s.done} / ${s.total} 份提交已完成`}
                {s.running > 0 && `，${s.running} 份处理中`}
            </p>
            <table>
                <tbody>
                    <TableRow a='Status' b={progress.status} />
                    <TableRow a='Cases' b={String(progress.cases)} />
                    <TableRow a='Submissions' b={`${s.done} / ${s.total}`} />
                    <TableRow a='Running' b={String(s.running)} />
                    <TableRow a='Started' b={progress.startedAt ? when(progress.startedAt) : '—'} />
                    <TableRow a='Deadline' b={progress.deadlineAt ? when(progress.deadlineAt) : '—'} />
                    <TableRow a='Finished' b={progress.finishedAt ? when(progress.finishedAt) : '—'} />
                </tbody>
            </table>
        </div>
    );
}

/**
 * 榜单面板：顶部一行状态说明 → 实时榜或 final 榜。
 *
 * **Final 栏常驻**，没有榜时居中一句话，不画空表；那句话由 `FinalPending`
 * 给出，顺带报系统测试进度。系统测试不再单开一栏——它只在 Final 里
 * 有意义。
 */
function LadderPanel({ id, track, live, myName, phase, page }: {
    id: string;
    track: string;
    live: EngineeringLive;
    myName: string | undefined;
    /** 题目的阶段（`ProblemStatus`）。只有 `ending` / `ended` 才提系统测试。 */
    phase: string;
    /** 'Ladder' 或 'Final'。 */
    page: string;
}) {
    const { ladder, final, systemTest } = live;

    return (
        <div className="container">
            {page === 'Ladder' && ladder && (
                <EngineeringLadderTable
                    id={id} track={track} rows={ladder.items} me={ladder.me} myName={myName}
                />
            )}
            {page === 'Final' && (
                final?.status === 'done'
                    ? <EngineeringLadderTable
                        id={id} track={track} rows={final.items} me={final.me} myName={myName}
                    />
                    : <FinalPending progress={systemTest} phase={phase} />
            )}
        </div>
    );
}

// ── page ────────────────────────────────────────────────────────────────────

export default function EngineeringProblem() {
    const data = useLoaderData() as LoaderData;
    const actionData = useActionData() as EngineeringActionResult;
    const params = useParams();
    const navigate = useNavigate();
    const id = params.id ?? '';
    const track = data.track;

    const [tab, setTab] = useState('Description');
    const [base] = useState({ user: data.user, problem: data.problem, files: data.files ?? null });
    /**
     * 轮询来的数据，**连同它属于哪条赛道一起存**。
     *
     * `/track` 变了组件不会重新挂载，`live` 还是上一条赛道的：新请求回来
     * 之前，右栏会把 fun 赛道的提交显示成 main 赛道的（榜同理）。存下
     * `track` 就能在渲染时判断这份数据是不是当前赛道的，不用 effect 去
     * 清空它——那是一次额外的渲染，而且和「第一次取数」抢时序。
     */
    const [liveState, setLiveState] = useState<{ track: string, live: EngineeringLive }>(
        { track, live: EMPTY_LIVE },
    );
    const live = liveState.track === track ? liveState.live : EMPTY_LIVE;

    const loggedIn = Boolean(base.user);
    /**
     * 面板仍然是固定四项，`tab` 不会越界。**保留派生这一步**是因为它同时
     * 是「`tab` 的合法值只有这四个」的断言：以后再加一栏，忘了处理旧值，
     * 这里会把它兜回 Description，而不是渲染出一片空白。
     */
    const shown = PAGES.includes(tab) ? tab : PAGES[0];

    /**
     * 刚交上去的这份的编号。它进依赖数组，作用只有一个：**提交之后强制取
     * 一轮新数据**——`live` 是上一次轮询的结果，不含刚创建的提交，而
     * effect 的其它依赖都没变，不重新跑就看不到新的那份。
     *
     * 之前这里是「回执说在评测，就一直轮询到它在历史里出现」，那条规则在
     * 会话过期时永远不会满足（历史一直 401、一直是空），会无限轮询。现在
     * 轮询只由 `isEvaluating(live)` 决定：服务端在 PUT 里同步写入这一行，
     * 所以这一次强制取数一定看得到它；看不到就说明取不到，停止是对的。
     */
    const actionReceipt = actionData?.type === 'submit' && !isEngineeringSubmitError(actionData.data)
        ? actionData.data
        : null;
    const evaluating = isEvaluating(live);

    /**
     * 取数 + 轮询，和 versus 的题目页同一个骨架（风格约定 §3.4）：
     * `setLive` 用函数式比较 `JSON.stringify`，内容没变就返回 `prev`。
     *
     * 依赖数组只有身份（id / track / 登录态）、面板、是否在评测，以及刚交
     * 上去那份的编号。面板进依赖是为了切过去时先取一轮新的——榜不自动刷新，
     * 切过来总得是新的（和 versus 一样）。`evaluating` 进依赖是「评测结束就
     * 停」的实现：它一变，effect 重跑，旧计时器在清理函数里被清掉。`receiptId`
     * 进依赖是「提交后立刻看到那一行」（见上）。
     */
    const receiptId = actionReceipt?.id ?? 0;
    useEffect(() => {
        let cancelled = false;
        let timer: number;

        const poll = async () => {
            const next = await loadLive(id, track, loggedIn, shown);
            if (!cancelled) {
                setLiveState(prev => prev.track === track
                    && JSON.stringify(next) === JSON.stringify(prev.live)
                    ? prev
                    : { track, live: next });
            }
            if (!cancelled && isEvaluating(next)) {
                timer = window.setTimeout(poll, POLL_MS);
            }
        };

        void poll();
        return () => { cancelled = true; clearTimeout(timer); };
    }, [id, track, loggedIn, shown, evaluating, receiptId]);

    const tracks = base.problem.tracks;
    const currentTrack = tracks.find(t => t.id === track);
    const nextTrack = tracks.length > 1
        ? tracks[(tracks.findIndex(t => t.id === track) + 1) % tracks.length]
        : null;
    const trackName = currentTrack?.name ?? track;
    const languages = base.problem.languages ?? ['python'];
    const myName = base.user?.username;

    return (
        <>
            <div className="container">
                <h2>{`${base.problem.title} · ${currentTrack?.name ?? track}`}</h2>
                <div>
                    <section className="cluster">
                        {/* 和 versus 同一个 `🔁` 前缀、同一套动作：点击走
                            `navigate`，赛道是 URL 里的一段（`:track`），所以切了
                            能收藏、能刷新、能后退。

                            工程题以前只能有一条赛道（X20），按钮是死的；X20 于
                            2026-11-29 改成 1–4 条，两条赛道跑同一批种子、各有各
                            的榜（典型用法是荣誉制分流）。

                            单赛道时按钮仍在但点了不动，`title` 说明原因——和
                            versus 一个写法，不因为「少一个可选项」就少一个标签。 */}
                        <button
                            className="tag"
                            onClick={() => {
                                if (!nextTrack) return;
                                navigate(`/problem/${id}/${nextTrack.id}`);
                            }}
                            title={nextTrack
                                ? `切换到 ${nextTrack.name}`
                                : '这个题目只有一条赛道'}
                        >
                            {'🔁' + trackName}
                        </button>
                        <div className="tag">{base.problem.status}</div>
                        {/* `ending` = 截止已过、系统测试还在跑。按 ongoing 的重量
                            渲染（`docs/api.md`「给前端的三处必改」②），加一句话说明
                            「结束了」和「结束了但还没出分」是两件事。 */}
                        {base.problem.status === 'ending' && <div className="tag">系统测试运行中</div>}
                    </section>
                    <section className="cluster">
                        {PAGES.map((name) => (
                            <button
                                key={name}
                                className={`tag${name === shown ? ' button-chosen' : ''}`}
                                onClick={() => setTab(name)}
                            >{name}</button>
                        ))}
                    </section>
                </div>
            </div>
            <hr />
            {shown === 'Description' && (
                <div className="container lr-container">
                    <div className="left-container">
                        <MarkdownView content={base.problem.statement} />
                    </div>
                    <div className="right-container">
                        {base.user ? (
                            <>
                                <h4>My Submission</h4>
                                <MySubmissionPanel id={id} track={track} live={live} />
                                <hr />
                                <SubmitForm
                                    actionData={actionData}
                                    track={track}
                                    languages={languages}
                                />
                            </>
                        ) : (
                            <>
                                <h4>My Submission</h4>
                                <p>请先登录后才能提交代码。</p>
                            </>
                        )}
                        <hr />
                        <h4>Resources</h4>
                        <ResourcesTable id={id} files={base.files} loggedIn={loggedIn} />
                    </div>
                </div>
            )}
            {shown === 'Submissions' && (
                <div className="container">
                    {loggedIn
                        ? <HistoryTable id={id} track={track} submissions={live.submissions} />
                        : <p className="center muted">登录后可见</p>}
                </div>
            )}
            {(shown === 'Ladder' || shown === 'Final') && (
                <LadderPanel
                    id={id} track={track} live={live} myName={myName}
                    phase={base.problem.status} page={shown}
                />
            )}
        </>
    );
}

/**
 * 我的提交历史：新的在前，顺序就是服务端的顺序（`submissions_of` 按 id 降序）。
 *
 * 「当前」那一列写 **`Yes` / 空白**，不用 ✓ 之类的符号——风格约定禁止用
 * emoji 当标点；「这一行是榜单用的那份」是数据，写成词最不容易误读。
 *
 * 和上面的 `MySubmissionPanel` 看着重复，但回答的是两个问题：「榜单上现在
 * 是哪一份」和「我交过哪些」。后者可能很长，前者是最后一次**非编译失败**
 * 的提交，可能排在列表的很后面。
 */
function HistoryTable({ id, track, submissions }: {
    id: string;
    track: string;
    submissions: EngineeringSubmission[];
}) {
    return (
        <div className="div-table">
            <table>
                <thead>
                    <tr>
                        <th>Id</th>
                        <th>Submitted</th>
                        <th>Language</th>
                        <th>Status</th>
                        <th>Score</th>
                        <th>Cases</th>
                    </tr>
                </thead>
                <tbody>
                    {submissions.map(s => (
                        <tr key={s.id}>
                            <th>
                                <Link to={`/problem/${id}/${track}/submission/${s.id}`}>{s.id}{s.isCurrent && '*'}</Link>
                            </th>
                            <th>{when(s.submittedAt)}</th>
                            <th>{s.language}</th>
                            <th>{s.status}</th>
                            {/* `…` 是「未完成的状态」（§2.2）：评测中的分数是部分和。 */}
                            <th>{s.status === 'evaluating' ? `${score(s.score)}…` : score(s.score)}</th>
                            <th>{`${s.casesDone} / ${s.casesTotal}`}</th>
                        </tr>
                    ))}
                </tbody>
            </table>
        </div>
    );
}
