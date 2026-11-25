import { Form, Link, useActionData, useLoaderData, useParams } from "react-router";
import MarkdownView from "../components/MarkdownView";
import { useEffect, useRef, useState, type ReactElement, type RefObject } from "react";
import { api } from "../api/client";
import { DiffElement, SubmissionLink } from "../components/Utils.js";
import { roundTo } from "./Utils.js";
import EloRating from "../components/EloRating.js";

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
    language: string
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
    submission?: Submission | null,
    match?: Match | null,
    ladder?: Ladder | null
};


function MatchRouter({ submission, match, actionData, track }: { submission: Submission | null, match: Match | null, actionData: { type: 'match', data: { match: Match } }, track: string }) {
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
function SubmitRouter({ user, actionData, track, live, languages }: {
    user: null | User,
    actionData?: {
        type: string
        data: {
            id: number,
            codeHash: string,
            language: string,
            error: {
                message: string,
            },
        },
    },
    track: string,
    live: Live,
    languages: string[]
}) {
    if (!user) return (<b>请先登录</b>);
    return (
        <Form method="post" action='.'>
            <input type='hidden' name='type' value='submit' />
            <input type='hidden' name='track' value={ track } />
            <select name='language' key={ live?.submission?.language ?? 'python' } defaultValue={ live?.submission?.language ?? 'python' }>
                { languages.map(e => (<option key={ e } value={ e }>{ e }</option>)) }
            </select>
            <textarea style={{ height: '256px' }} maxLength={262144} name='code' placeholder={ live?.submission?.id ? `Current: ${live.submission.id} (${live.submission.language})\nSubmitAt: ${new Date(live.submission.submittedAt).toLocaleString()}\n-----------------------\n${live.submission.codeHash}` : 'Put your code here...'} required></textarea>
            { actionData?.type === 'submit' ? (<button disabled>{ actionData.data.codeHash ? <>代码已提交 - { actionData.data.language }-{ actionData.data.codeHash.substring(0, 7) }</> : <>无法提交 - { actionData.data.error.message }</> }</button>) : (<button>提交！</button>) }
        </Form>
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

function LadderTable({ id, ladder, user, refLive }: { id:string, ladder: Ladder | null, user: null | User, refLive: RefObject<Live> }) {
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

            ladderElements.push((
                <tr key={e.username}>
                    <th><LayoutMe v={`${e.rank}`} /></th>
                    <th><LayoutMe v={ <EloRating rating={e.rating}>{ e.username }</EloRating>  } /></th>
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
function MiniGamesTable({ id, games, user }: { id: string, games: Game[] | null, user: User | null }) {
    const gameElements: ReactElement[] = [];
    if (games && games?.forEach && user) {
        games.forEach(e => {
            const [opponent, oppoRating, hash, lang, sid, before, after, result ] = e.playerA === user.username ? [ e.playerB, e.ratingBAfter, e.codeHashB, e.languageB, e.submissionB, e.ratingABefore, e.ratingAAfter, e.result === 'a_win' ] : [ e.playerA, e.ratingAAfter, e.codeHashA, e.languageA, e.submissionA, e.ratingBBefore, e.ratingBAfter, e.result === 'b_win' ];
            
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
                    <th>{ <Link to={`./record/${e.recordId}`} >{ e.recordId }</Link> }</th>
                    <th>{ resultElement }</th>
                    <th>{ <EloRating rating={oppoRating}>{opponent}</EloRating> } - <SubmissionLink id={id} sid={sid}>{`${lang}-${hash.substring(0, 7)}`}</SubmissionLink></th>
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
function GamesTable({ id, games }: { id: string, games: Game[] | null }) {
    const gameElements: ReactElement[] = [];
    if (games && games?.forEach) {
        games.forEach(e => {
            gameElements.push((
                <tr key={ e.finishedAt }>
                    <th><Link to={`./record/${e.recordId}`}>{ e.recordId }</Link></th>
                    <th>{ e.result }</th>
                    <th>{ <EloRating rating={e.ratingAAfter}>{e.playerA}</EloRating> } - { <SubmissionLink id={id} sid={e.submissionA}>{`${e.languageA}-${e.codeHashA.substring(0, 7)}`}</SubmissionLink> }</th>
                    <th><DiffElement before={e.ratingABefore} after={e.ratingAAfter} /></th>
                    <th>{  <EloRating rating={e.ratingBAfter}>{e.playerB}</EloRating> } - { <SubmissionLink id={id} sid={e.submissionB}>{`${e.languageB}-${e.codeHashB.substring(0, 7)}`}</SubmissionLink> }</th>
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
            out.submission = await api.problems_id_tracks_id_mysubmission(id, trackId).then(e => e.json());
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
    const actionData = useActionData();
    const params = useParams();
    const tracks = initData.problem.tracks;
    
    
    const [status, setStatus] = useState(0);
    const [track, setTrack] = useState(0);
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
    return (
        <>
            <div className="container">
                <h2>{ base.problem.title } · <Link to={`./stats?track=${tracks[track].id}`}>Stats</Link></h2>
                <div>
                    <section className="cluster">
                        <button className='tag' onClick={() => { setTrack((track + 1) % tracks.length); }}> { '🔁' + tracks[track].name } </button>
                        <div className="tag">{ base.problem.status }</div>
                        <div className="tag">{ base.problem.endsAt }</div>
                    </section>
                    <section className="cluster">
                        <PageSwitchButton type={0} status={status} setStatus={setStatus} />
                        <PageSwitchButton type={1} status={status} setStatus={setStatus} />
                        <PageSwitchButton type={2} status={status} setStatus={setStatus} />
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
                            <MiniGamesTable id={params.id} games={ live?.games?.items ?? null } user={ base.user } />
                            <hr />
                            <MatchRouter submission={ live?.submission ?? null } match={ live?.match ?? null } actionData={ actionData } track={tracks[track].id} />
                            <hr />
                            <SubmitRouter user={ base.user } actionData={ actionData } track={ tracks[track].id } live={ live } languages={ base.problem.languages ?? ['python'] } />
                            <hr />
                            <h4>Resources</h4>
                            <ResourcesTable id={ params.id } files={ base.files } user={ base.user } />
                        </div>
                    </div>
                ), (
                    <div className="container">
                        <LadderTable id={ params.id } ladder={ live?.ladder ?? null } user={ base.user } refLive={refLive} />
                    </div>
                ), (
                    <div className="container">
                        <GamesTable id={ params.id } games={ live.games?.items ?? null } />
                    </div>
                )][status]
            }
        </>
    )
}