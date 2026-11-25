import { Form, Link, useActionData, useLoaderData, useNavigate, useParams } from "react-router";
import MarkdownView from "../components/MarkdownView";
import { useEffect, useRef, useState, type ReactElement, type RefObject } from "react";
import { api } from "../api/client";
import { DiffElement, SubmissionLink } from "../components/Utils.js";
import { formatBytes, roundTo } from "./Utils.js";
import EloRating from "../components/EloRating.js";
import type { MySubmission, SubmissionReceipt, Track } from "../api/types.js";

type Match = {
    id: number,
    status: string,
    queuedAt: string,
    startedAt: string | null,
    gamesCompleted: number,
    gamesTarget: number,
};
type Submission = {
    id: number,
    submittedAt: string,
    sizeBytes: number,
    frozen: boolean,
    codeHash: string,
    language: string,
    // 后四个字段见 `docs/接口变更-前端清单.md` §3.2。`modelBytes` 是
    // 「这条提交扣了多少配额」，不是模型多大；模型状态见 `SubmissionMeta`。
};
type Game = {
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
type User = {
    id: number,
    username: string,
    isAdmin: boolean
};
type LadderItem = {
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
type Ladder = {
    status: string,
    items: LadderItem[]
};
type Live = {
    games?: { items: Game[] },
    submission?: SubmissionMeta | null,
    match?: Match | null,
    ladder?: Ladder | null
};

/**
 * 我在这条赛道上的提交：`Submission` 加上模型和配额。
 *
 * 单独起个名字（而不是把 `Submission` 加宽）是因为 `Live.submission` 的
 * 形状是由 `/mysubmission` 决定的，而它现在确实多返回这四个字段
 * （清单 §3.2）。名字叫 Meta 是为了和「时间线里的提交事件」区分。
 */
type SubmissionMeta = Submission & Pick<MySubmission,
    'modelBytes' | 'modelHash' | 'quotaUsedBytes' | 'quotaTotalBytes'>;

/** 提交失败时 action 返回的形状（服务端的 `{"error": {...}}` 原样带上）。 */
type SubmitError = { error: { code?: string, message?: string } };

/** 表单动作的返回值（`Problem.action.ts`）。 */
type ActionResult =
    | { type: 'submit', track: string, data: SubmissionReceipt | SubmitError }
    | { type: 'match', data: { match: Match } }
    | null;

/**
 * 这份回执是不是失败。
 *
 * 判据是「有没有 `error` 键」而不是 HTTP 状态：action 已经把状态码翻成了
 * 这个形状，页面只认形状。`SubmissionReceipt` 里没有 `error` 字段，
 * 所以这个判断不会和成功混淆。
 */
function isSubmitError(data: SubmissionReceipt | SubmitError): data is SubmitError {
    return typeof data === 'object' && data !== null && 'error' in data;
}

/**
 * 单次上传的大小上限，和 `server/.../versus/store.py` 的 `MODEL_MAX_BYTES`
 * 一致。这里只是提前拦一下，服务端仍然会再查——客户端检查能避免把 64 MiB
 * 白传一遍，服务端检查才是真正的门。
 */
const MODEL_MAX_BYTES = 64 * 1024 * 1024;

/** 代码上限，和 `server/.../config.py` 的 `code_max_bytes` 一致。 */
const CODE_MAX_BYTES = 256 * 1024;

function MatchRouter({ submission, match, actionData, track }: { submission: SubmissionMeta | null, match: Match | null, actionData: ActionResult, track: string }) {
    if (actionData?.type && actionData.type === 'match') {
        return (
            <Form><button disabled> { `匹配成功！${actionData.data.match.id}` }</button></Form>
        );
    }
    if (!match) {
        if (!submission || !submission.id) return (
            <Form><button disabled>尚未提交，请提交你的代码后再匹配...</button></Form>
        );
        else if (submission.frozen) return (
            <Form><button disabled>代码已冻结，请提交你的代码后再匹配...</button></Form>
        );
        else return (
            <Form method="post" action={ `.` }>
                <input type='hidden' name='type' value='match' />
                <input type='hidden' name='track' value={ track } />
                <button>开始匹配！</button>
            </Form>
        )
    }
    const inQueue = match.status === 'queued';
    return (
        <Form>
            <button disabled>
                { inQueue
                    ? '正在队列中，等待对手…'
                    : `正在对战中 ${match.gamesCompleted} / ${match.gamesTarget}` }
            </button>
        </Form>
    );
}

/**
 * 提交表单。
 *
 * 比原版多了三样东西，都来自 `docs/接口变更-前端清单.md` §4.1：
 *
 * 1. **可选的文件输入**（`accept=".bin"`）。不选 = 沿用上一次的模型。
 * 2. **上传前的本地检查**：超过 64 MiB 直接拦下，不浪费一次上传；
 *    并显示「这次会扣多少配额」。
 * 3. **配额与模型状态**：加载时读 `/mysubmission` 的四个字段，提交后用
 *    回执里的四个字段更新——两者形状一样，所以 `ModelState` 只写一次。
 */
function SubmitRouter({ user, actionData, track, live, languages, codeMaxBytes }: {
    user: null | User,
    actionData: ActionResult,
    track: string,
    live: Live,
    languages: string[],
    codeMaxBytes: number,
}) {
    // 选中的文件。`null` 是「不传模型」的明确表示——不是「保持上次选择」。
    // 和提交回执绑在一起存：换了一次成功的提交，旧的选取自动作废，
    // 不需要 effect 去清（那会多一轮渲染，而且 lint 也不让）。
    const [picked, setPicked] = useState<{ key: string, file: File | null, error: string | null }>({
        key: 'none', file: null, error: null,
    });
    // 代码字数。和 textarea 的 maxLength 一起用：maxLength 只拦「超了不让输入」，
    // 不告诉人离上限还有多远，而 256 KiB 是会被 400 退回来的硬线。
    const [codeBytes, setCodeBytes] = useState(0);
    // 文件输入的 DOM 节点：选了一个超限的文件时要把它清空，
    // 否则表单会继续带着那个文件提交（用户从界面上看不出来）。
    const fileRef = useRef<HTMLInputElement>(null);

    const submission = live.submission;
    const rawReceipt = actionData?.type === 'submit' ? actionData.data : null;
    /**
     * 回执只在**它自己那条赛道**上有效。
     *
     * 配额是每人每赛道算的（清单 §2.3），模型也是按赛道挂的。切了赛道还
     * 显示上一条的回执，等于把 AI 赛道的 128 MiB 显示在人类赛道上——而人
     * 恰好可能就是因为另一条赛道快满了才切过来的。轮询值（`live.submission`）
     * 本来就是按当前赛道取的，不会错；错的只可能是这份回执。
     *
     * 错误提示同理：在 AI 赛道撞了配额，切到人类赛道不该还红着。
     */
    const onThisTrack = actionData?.type === 'submit' && actionData.track === track;
    const receiptError = onThisTrack && rawReceipt && isSubmitError(rawReceipt)
        ? rawReceipt.error
        : null;
    const receipt: SubmissionReceipt | null =
        onThisTrack && rawReceipt && !isSubmitError(rawReceipt) ? rawReceipt : null;
    // 提交成功后以回执为准：它是这次操作的结果，比轮询来的旧值新。
    // 提交失败时没有那四个字段，退回轮询值（配额显示不该因为一次失败就消失）。
    const shown: SubmissionMeta | null = receipt
        ? {
            id: receipt.id,
            submittedAt: receipt.submittedAt,
            sizeBytes: receipt.sizeBytes,
            codeHash: receipt.codeHash,
            language: receipt.language,
            frozen: receipt.frozen,
            modelBytes: receipt.modelBytes,
            modelHash: receipt.modelHash,
            quotaUsedBytes: receipt.quotaUsedBytes,
            quotaTotalBytes: receipt.quotaTotalBytes,
        }
        : submission ?? null;

    /**
     * 成功回执的「朝代」。它一变，上一次的文件选择就作废。
     *
     * 为什么不在提交成功后用 effect 清空：提交是异步的，`onSubmit` 那一刻
     * 还不知道成没成功；而 effect 里 `setState` 会多一轮渲染（lint 规则
     * `set-state-in-effect` 也不允许）。用「派生」的办法，选中值和它所属的
     * 回执绑在一起，换了回执就自动读不到旧值——没有需要清的中间状态。
     *
     * 用 `date` 而不是只用 id：服务端时间戳是秒级，同一秒内两次提交的
     * `id` 不同、但把 `submittedAt` 也算进来更保险（也是给人看的身份）。
     */
    const pickKey = receipt ? `${receipt.id}@${receipt.submittedAt}` : 'none';
    /*
     * 用户切了「提交新模型」这个意图的任何一刻，都要把上一次的选择作废。
     * 否则：选了 60 MiB 模型 → 直接换个页面不提交 → 回来（回执没变）
     * 还会看到那个文件挂着，而 `fileRef` 的 DOM 值是空的——两者对不上。
     * 这里用 `null` 表示「没选」，语义和 `picked.key === pickKey` 一致。
     */
    const model = picked.key === pickKey ? picked.file : null;
    const localError = picked.key === pickKey ? picked.error : null;

    if (!user) return (<b>请先登录</b>);

    const afterUpload = shown && shown.modelHash && shown.quotaTotalBytes > 0
        ? shown.quotaUsedBytes + (model?.size ?? 0)
        : null;
    const overQuota = shown !== null && model !== null
        && shown.quotaTotalBytes > 0
        && shown.quotaUsedBytes + model.size > shown.quotaTotalBytes;

    const onFile = (file: File | null) => {
        if (!file || file.size === 0) {
            setPicked({ key: pickKey, file: null, error: null });
            return;
        }
        if (file.size > MODEL_MAX_BYTES) {
            setPicked({
                key: pickKey,
                file: null,
                error: `${file.name} 是 ${formatBytes(file.size)}，超过单次上限 ${formatBytes(MODEL_MAX_BYTES)}。没有上传。`,
            });
            if (fileRef.current) fileRef.current.value = '';
            return;
        }
        setPicked({ key: pickKey, file, error: null });
    };

    // 本地能拦的全在这里拦：它们都会让服务端把整个请求退回来，
    // 而拦在本地至少省掉一次白传（模型最大 64 MiB）。
    const blocked = localError !== null || overQuota || codeBytes > codeMaxBytes;

    return (
        <Form
            method="post"
            action="."
            encType="multipart/form-data"
            onSubmit={(event) => {
                // `preventDefault` 之后 React Router 不会发请求。
                if (blocked) event.preventDefault();
            }}
        >
            <input type='hidden' name='type' value='submit' />
            <input type='hidden' name='track' value={ track } />
            <select name='language' key={ shown?.language ?? 'python' } defaultValue={ shown?.language ?? 'python' }>
                { languages.map(e => (<option key={ e } value={ e }>{ e }</option>)) }
            </select>
            <textarea
                style={{ height: '256px' }}
                maxLength={codeMaxBytes}
                name='code'
                placeholder={ shown?.id ? `Current: ${shown.id} (${shown.language})\nSubmitAt: ${new Date(shown.submittedAt).toLocaleString()}\n-----------------------\n${shown.codeHash}` : 'Put your code here...' }
                // `maxLength` 数字符（UTF-16 码元），而服务端限制的是 UTF-8 字节。
                // 中文代码一个字算 3 字节，所以必须按字节再数一遍。
                onChange={e => setCodeBytes(new TextEncoder().encode(e.target.value).length)}
                required
            ></textarea>
            <div className={`code-size${codeBytes > codeMaxBytes * 0.9 ? ' code-size--warn' : ''}`}>
                代码 {formatBytes(codeBytes)} / {formatBytes(codeMaxBytes)}
                {codeBytes > codeMaxBytes && <b> —— 超过上限，提交会被拒绝</b>}
            </div>

            <div className="model-upload">
                <input
                    ref={fileRef}
                    // 回执一变就换一个 DOM 节点：文件输入的值只有浏览器能清，
                    // 而 React 的 `value` 对 file input 不生效。换 key 让 React
                    // 重新挂载它，等于清空——否则提交成功后表单里还留着那个
                    // 几十 MiB 的文件，界面却写着「不选文件」。
                    key={pickKey}
                    id="model-file"
                    type="file"
                    name="model"
                    accept=".bin"
                    onChange={e => onFile(e.target.files?.[0] ?? null)}
                />
                <small className="muted">
                    {model
                        ? <>已选 <b>{model.name}</b>（{formatBytes(model.size)}）</>
                        : <>沿用上一次的模型或不使用模型</>}
                </small>
                {localError && <small className="error-text">{localError}</small>}
                {overQuota && shown && model && (
                    <small className="error-text">
                        这次要扣 {formatBytes(model.size)}，但本赛道只剩 {formatBytes(Math.max(0, shown.quotaTotalBytes - shown.quotaUsedBytes))}。
                        传上去会被服务端拒绝（409）。换个小一点的模型，或者不传。
                    </small>
                )}
                {afterUpload !== null && shown && model && (
                    <small className="muted">
                        上传后本赛道累计：{formatBytes(afterUpload)} / {formatBytes(shown.quotaTotalBytes)}
                    </small>
                )}
            </div>

            { receiptError
                ? (<button disabled>{ `无法提交 - ${receiptError.message ?? '未知错误'}` }</button>)
                : receipt
                    ? (<button disabled>{ <>代码已提交 - { receipt.language }-{ receipt.codeHash.substring(0, 7) }</> }</button>)
                    : (<button>提交！</button>) }

            {shown && <SubmitStatus submission={shown} receipt={receipt} />}
        </Form>
    );
}

/**
 * 表单下面那块「当前状态」：这次提交的结果 + 模型状态 + 配额。
 *
 * 分三行而不是挤成一句，因为它们是三个不同的问题：
 * 「我刚才那次提交成功了吗」「我现在挂着哪个模型」「我还有多少额度」。
 */
function SubmitStatus({ submission, receipt }: { submission: SubmissionMeta, receipt: SubmissionReceipt | null }) {
    const hasQuota = submission.quotaTotalBytes > 0;
    return (
        <div className="submit-status">
            <ModelState modelBytes={submission.modelBytes} modelHash={submission.modelHash} />
            {hasQuota
                ? <QuotaBar used={submission.quotaUsedBytes} total={submission.quotaTotalBytes} label="本赛道上传配额" />
                : (
                    <small className="muted">
                        读不到配额（提交还没有返回模型信息）。刷新页面再试。
                    </small>
                )}
            {receipt?.replacedId
                ? <small className="muted">顶替了提交 #{receipt.replacedId}。</small>
                : null}
        </div>
    );
}

function ResourcesTable({ id, files, user }: { id: string, files: { name: string, sizeBytes: number }[] | null, user: User | null }) {
    const gameElements: ReactElement[] = [];
    if (files && files?.forEach && user) {
        files.forEach(e => {
            gameElements.push((
                <tr key={e.name}>
                    <th><a href={`/api/problem/${id}/resources/${encodeURIComponent(e.name)}`} download>{ e.name }</a></th>
                    <th>{e.sizeBytes}</th>
                </tr>
            ));
        });
    }
    return (
        <table className='Resources-table'>
            <thead>
                <tr>
                    <th>Files</th>
                    <th>Size</th>
                </tr>
            </thead>
            <tbody>
                {gameElements}
            </tbody>
        </table>
    );
}

function LadderTable({ id, ladder, user, refLive, track }: { id:string, ladder: Ladder | null, user: null | User, refLive: RefObject<Live>, track: string }) {
    const items = ladder?.items;
    const ladderElements: ReactElement[] = [];
    const oldLadder = new Map<string, LadderItem>();
    // console.log(refLive.current);
    if (refLive.current.ladder?.items?.forEach) {
        refLive.current.ladder.items.forEach(e => {
            oldLadder.set(e.username, e);
        });
    }
    if (items?.forEach) {
        items.forEach(e => {
            let LayoutMe = ({v} : { v: string | ReactElement}) => (<>{v}</>);
            if (e.username === user?.username) LayoutMe = ({v} : { v: string | ReactElement}) => (<b>{v}</b>);

            const oldItem = oldLadder.get(e.username);

            // Every name in the ladder links to that player's history on this track.
            // The page already knows the problem and the track, so the link is
            // relative to where we are.
            const name = <PlayerLink id={id} username={e.username} rating={e.rating} track={track} />;

            ladderElements.push((
                <tr key={e.username}>
                    <th><LayoutMe v={`${e.rank}`} /></th>
                    <th><LayoutMe v={ name } /></th>
                    <th><LayoutMe v={<DiffElement before={oldItem?.rating ?? null} after={e.rating} />} /></th>
                    <th><LayoutMe v={<DiffElement before={oldItem ? (oldItem.wins * 100 / (oldItem.wins + oldItem.draws + oldItem.losses)) : null} after={(e.wins * 100 / (e.wins + e.draws + e.losses))} proceed={roundTo} />} /></th>
                    <th><LayoutMe v={<DiffElement before={oldItem ? (oldItem.draws * 100 / (oldItem.wins + oldItem.draws + oldItem.losses)) : null} after={(e.draws * 100 / (e.wins + e.draws + e.losses))}  proceed={roundTo} />} /></th>
                    <th><LayoutMe v={<DiffElement before={oldItem?.gamesPlayed ?? null} after={ e.gamesPlayed } /> } /></th>
                    <th><LayoutMe v={<SubmissionLink id={id} sid={e.current.submissionId.toString()}>{`${e.current.language}-${e.current.codeHash.substring(0, 7)}`}</SubmissionLink>} /></th>
                    <th><LayoutMe v={ new Date(e.lastSubmitAt).toLocaleString() } /></th>
                </tr>
            ));
        });
    }
    return (
        <div className='container div-table'>
            <table className='Ladder-table'>
                <thead>
                    <tr>
                        <th>Rank</th>
                        <th>Name</th>
                        <th>Rating</th>
                        <th>Win Rate</th>
                        <th>Draw Rate</th>
                        <th>Total Games</th>
                        <th>Code</th>
                        <th>Last Submit</th>
                    </tr>
                </thead>
                <tbody>
                    { ladderElements }
                </tbody>
            </table>
        </div>
    );
}
function MiniGamesTable({ id, games, user, track }: { id: string, games: Game[] | null, user: User | null, track: string }) {
    const gameElements: ReactElement[] = [];
    if (games && games?.forEach && user) {
        games.forEach(e => {
            const [opponent, oppoRating, lang, sid, before, after, result ] = e.playerA === user.username ? [ e.playerB, e.ratingBAfter, e.languageB, e.submissionB, e.ratingABefore, e.ratingAAfter, e.result === 'a_win' ] : [ e.playerA, e.ratingAAfter, e.languageA, e.submissionA, e.ratingBBefore, e.ratingBAfter, e.result === 'b_win' ];

            let resultElement, deltaElement;
            if (e.result !== 'a_win' && e.result !== 'b_win') {
                resultElement = <b>{ e.result }</b>;
                deltaElement = <></>;
            } else {
                resultElement = result ? (<b className="color-green">win</b>) : (<b className="color-red">lose</b>);
                deltaElement  = <DiffElement before={before} after={after} />;
            }

            gameElements.push((
                <tr key={ e.recordId }>
                    <th>{ <Link to={`../record/${e.recordId}`} >{ e.recordId }</Link> }</th>
                    <th>{ resultElement }</th>
                    <th>{ <PlayerLink id={id} username={opponent} rating={oppoRating} track={track} /> } - <SubmissionLink id={id} sid={sid}>{`${lang}`}</SubmissionLink></th>
                    <th>{ deltaElement }</th>
                    <th>{ new Date(e.finishedAt).toLocaleString() }</th>
                </tr>
            ));
        });
    }
    return (
        <table className='games-table'>
            <thead>
                <tr>
                    <th>Result</th>
                    <th>Opponent</th>
                    <th>Rating</th>
                    <th>Time</th>
                </tr>
            </thead>
            <tbody>
                {gameElements}
            </tbody>
        </table>
    );
}
/**
 * A player's name, linked to their history on the track you are looking at:
 * `/problem/gomoku/ai/history?user=alice`.
 *
 * The track stays in the path (it already is), the person goes in the query
 * -- the same split everywhere else in the app. Spelled once here for all
 * three places a name appears (ladder, mini games, games); three copies is
 * how one of them ends up pointing somewhere else.
 */
function PlayerLink({ id, username, rating, track }: {
    id: string; username: string; rating: number; track: string;
}) {
    return (
        <Link
            to={`/problem/${id}/${track}/history?user=${encodeURIComponent(username)}`}
            className="player-link"
        >
            <EloRating rating={rating}>{username}</EloRating>
        </Link>
    );
}

function GamesTable({ id, games, track }: { id: string, games: Game[] | null, track: string }) {
    const gameElements: ReactElement[] = [];
    if (games && games?.forEach) {
        games.forEach(e => {
            gameElements.push((
                <tr key={ e.finishedAt }>
                    <th><Link to={`../record/${e.recordId}`}>{ e.recordId }</Link></th>
                    <th>{ e.result }</th>
                    <th>{ <PlayerLink id={id} username={e.playerA} rating={e.ratingAAfter} track={track} /> } - { <SubmissionLink id={id} sid={e.submissionA}>{`${e.languageA}`}</SubmissionLink> }</th>
                    <th><DiffElement before={e.ratingABefore} after={e.ratingAAfter} /></th>
                    <th>{ <PlayerLink id={id} username={e.playerB} rating={e.ratingBAfter} track={track} /> } - { <SubmissionLink id={id} sid={e.submissionB}>{`${e.languageB}`}</SubmissionLink> }</th>
                    <th><DiffElement before={e.ratingBBefore} after={e.ratingBAfter} /></th>
                    <th>{ `${new Date(e.finishedAt).toLocaleString()}` }</th>
                </tr>
            ));
        });
    }
    return (
        <div className="div-table">
            <table>
                <thead>
                    <tr>
                        <th>Id</th>
                        <th>Result</th>
                        <th>A</th>
                        <th>A-Rating</th>
                        <th>B</th>
                        <th>B-Rating</th>
                        <th>Time</th>
                    </tr>
                </thead>
                <tbody>
                    {gameElements}
                </tbody>
            </table>
        </div>
    );
}

const pages = ['Description', 'Ladder', 'Games'];
function PageSwitchButton({ type, status, setStatus }: { type: number, status: number, setStatus: (type: number) => void }) {
    return <button className={`tag${ type === status ? ' button-chosen' : '' }`} onClick={ () => { setStatus(type); } }>{ pages[type] }</button>
}
async function upgradeLive(id: string, base: { user: User }, status: number, trackId: string): Promise<Live> {
    const out: Live = {};
    if (base.user) {
        if (status === 0) {
            out.games = await api.problems_id_tracks_id_games(id, trackId, 1, 10, base.user.username).then(e => e.json());
            // 404 是「还没提交过」，不是错误。轮询不该因为这件事中断。
            out.submission = await api.problems_id_tracks_id_mysubmission(id, trackId)
                .then(e => e.ok ? e.json() : null);
            out.match = (await api.problems_id_tracks_id_match(id, trackId).then(e => e.json())).match;
        } else if (status === 2) {
            out.games = await api.problems_id_tracks_id_games(id, trackId, 1).then(e => e.json());
        }
    }
    if (status === 1) {
        out.ladder = await api.problems_id_tracks_id_ladder(id, trackId).then(e => e.json());
    }
    return out;
}

export default function Problem() {
    const initData = useLoaderData();
    const actionData = useActionData() as ActionResult;
    const params = useParams();
    const navigate = useNavigate();
    const tracks: Track[] = initData.problem.tracks;

    // The track comes from the URL: `/problem/gomoku/ai`. `loadProblem` has
    // already redirected an unknown one, so this index is always valid; the
    // fallback only covers a pack that declares no tracks at all.
    const trackId: string = initData.track;
    const track = Math.max(0, tracks.findIndex((t) => t.id === trackId));

    const [status, setStatus] = useState(0);
    const [base] = useState({ user: initData.user, files: initData.files, problem: initData.problem });
    const [live, setLive] = useState<Live>({});

    const refLive = useRef<Live>({});
    // console.log(data);

    useEffect(() => {
        let cancelled = false;
        let timer: number;

        const poll = async () => {
            try {
                const obj = await upgradeLive(params.id ?? '', base, status, tracks[track].id);
                if (!cancelled) {
                    setLive(prev => {
                        if (JSON.stringify(obj) === JSON.stringify(prev)) {
                            return prev;
                        } else {
                            refLive.current = prev;
                            return obj;
                        }
                    });
                }
            } catch {
                cancelled = true;
            }
            if (!cancelled) {
                timer = window.setTimeout(poll, 5000);
            }
        };

        timer = window.setTimeout(() => { setLive({}); }, 0);
        timer = window.setTimeout(poll, 0);
        return () => { cancelled = true; clearTimeout(timer); }
    }, [status, track]);

    if (!params.id) return <h1>?</h1>;

    const currentTrack = tracks[track];

    return (
        <>
            <div className="container">
                <h2>{ base.problem.title }</h2>
                <div>
                    <section className="cluster">
                        {/* A real <button>, not a styled <div>.
                            A `div` carries only `.tag`'s box model; a button
                            also picks up Pico's button variables, and the two
                            are not the same height. That was the "a little
                            taller" regression.

                            No `type` attribute, matching the original: this
                            button is not inside a form, so it cannot submit
                            one, and adding `type="button"` only opts it into
                            Pico's `[type=button]` selectors.

                            Still an address underneath -- it navigates to
                            `/problem/gomoku/<next>` rather than flipping local
                            state, so a track stays bookmarkable. */}
                        <button
                            className="tag"
                            onClick={() => {
                                if (tracks.length < 2) return;
                                const next = tracks[(track + 1) % tracks.length];
                                navigate(`/problem/${params.id}/${next.id}`);
                            }}
                            title={tracks.length < 2
                                ? '这个题目只有一条赛道'
                                : `切换到 ${tracks[(track + 1) % tracks.length].name}`}
                        >
                            {'🔁' + currentTrack.name}
                        </button>
                        <div className="tag">{ base.problem.status }</div>
                        <div className="tag">{ base.problem.endsAt }</div>
                    </section>
                    <section className="cluster">
                        {pages.map((_, i) => (
                            <PageSwitchButton key={pages[i]} type={i} status={status} setStatus={setStatus} />
                        ))}
                    </section>
                </div>
            </div>
            <hr />
            {
                [(
                    <div className="container lr-container">
                        <div className="left-container">
                            <MarkdownView content={ base.problem.statement }/>
                        </div>
                        <div className="right-container">
                            <h4>Games</h4>
                            <MiniGamesTable id={params.id} games={ live?.games?.items ?? null } user={ base.user } track={currentTrack.id} />
                            <hr />
                            <MatchRouter submission={ live?.submission ?? null } match={ live?.match ?? null } actionData={ actionData } track={currentTrack.id} />
                            <hr />
                            <SubmitRouter
                                user={ base.user }
                                actionData={ actionData }
                                track={ currentTrack.id }
                                live={ live }
                                languages={ base.problem.languages ?? ['python'] }
                                codeMaxBytes={CODE_MAX_BYTES}
                            />
                            <hr />
                            <h4>Resources</h4>
                            <ResourcesTable id={ params.id } files={ base.files } user={ base.user } />
                        </div>
                    </div>
                ), (
                    <div className="container">
                        <LadderTable id={ params.id } ladder={ live?.ladder ?? null } user={ base.user } refLive={refLive} track={currentTrack.id} />
                    </div>
                ), (
                    <div className="container">
                        <GamesTable id={ params.id } games={ live.games?.items ?? null } track={currentTrack.id} />
                    </div>
                )][status]
            }
        </>
    )
}

// ── 配额与模型状态 ────────────────────────────────────────────────────
/**
 * 警戒阈值。
 *
 * 80% 开始变黄、95% 变红。不是为了好看：**配额不退**，撞上 512 MiB 之后
 * 就再也传不了新模型，只能等下一次比赛。提前一截警告比撞墙后再解释有用。
 *
 * 这两个数只在这里定义一次，进度条和文字提示都读它。
 */
const WARN_RATIO = 0.8;
const DANGER_RATIO = 0.95;

function levelOf(ratio: number): 'ok' | 'warn' | 'danger' {
    if (ratio >= DANGER_RATIO) return 'danger';
    if (ratio >= WARN_RATIO) return 'warn';
    return 'ok';
}

const LEVEL_TEXT = {
    ok: '',
    warn: '余额不多了。',
    danger: '快用完了——配额不会退还，用完就传不了新模型。',
};


/** Fixed MiB: quotas are always large numbers, so a unit that moves around
 * makes them hard to compare. */
function formatMiB(bytes: number): string {
    return `${(bytes / (1024 * 1024)).toFixed(1)} MiB`;
}

export function QuotaBar({ used, total, label }: { used: number; total: number; label?: string }) {
    if (!Number.isFinite(total) || total <= 0) {
        return (
            <div className="quota quota--ok">
                <div className="quota-head">
                    <span>{label ?? '上传配额'}</span>
                    <span className="quota-number">读不到配额上限</span>
                </div>
            </div>
        );
    }
    const ratio = Math.min(1, Math.max(0, used / total));
    const level = levelOf(ratio);
    return (
        <div className={`quota quota--${level}`}>
            <div className="quota-head">
                <span>{label ?? '上传配额'}</span>
                <span className="quota-number">
                    {formatMiB(used)} / {formatMiB(total)}
                    <span className="quota-pct">（{(ratio * 100).toFixed(0)}%）</span>
                </span>
            </div>
            <progress value={used} max={total} aria-label={label ?? '上传配额'} />
            {LEVEL_TEXT[level] && <small className="quota-warn">{LEVEL_TEXT[level]}</small>}
        </div>
    );
}


export function ModelState({ modelBytes, modelHash }: {
    modelBytes: number;
    modelHash: string | null;
}) {
    if (!modelHash) return null;

    const inherited = modelBytes === 0;
    return (
        <div className="model-state">
            <div className="model-state-line">
                {inherited ? (
                    <>
                        <span className="tag tag--outline tag--sm">沿用上次</span>
                        {' '}这条提交没有更换模型，<b>不扣配额</b>。
                    </>
                ) : (
                    <>
                        <span className="tag tag--primary tag--sm">本次上传</span>
                        {' '}模型 {formatMiB(modelBytes)}，<b>已扣配额</b>。
                    </>
                )}
            </div>
            <div className="model-state-line model-hash">
                模型哈希 <code>{modelHash.slice(0, 16)}…</code>
                {/* 哈希是公开的（清单 §3.3）：让人能确认「换没换模型」而看不见内容。 */}
            </div>
        </div>
    );
}

