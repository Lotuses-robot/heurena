import { Form, useActionData, useLoaderData, useParams } from "react-router";
import MarkdownView from "../components/MarkdownView";
import { useEffect, useState, type ReactElement } from "react";
import { api } from "../api/client";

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
    frozen: boolean
};
type Game = {
    recordId: number,
    track: string,
    finishedAt: string,
    playerA: string,
    playerB: string,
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

type Ladder = {
    status: string,
    items: { rank: number, username: string, rating: number, wins: number, losses: number, draws: number, gamesPlayed: number, lastSubmitAt: string, lastGameAt: string }[]
};

type Live = {
    games?: { items: Game[] },
    submission?: Submission | null,
    match?: Match | null,
    ladder?: Ladder | null,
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
function SubmitRouter({ user, actionData, track }: {
    user: null | User,
    actionData?: {
        type: string
        data: {
            id: number,
            sizeBytes: number,
        }
    },
    track: string
}) {
    if (!user) return (<b>请先登录</b>);
    return (
        <Form method="post" action='.'>
            <input type='hidden' name='type' value='submit' />
            <input type='hidden' name='track' value={ track } />
            <textarea maxLength={262144} name='code' placeholder="Put your code here..." required></textarea>
            { actionData?.type === 'submit' ? (<button disabled>代码已提交 - {actionData.data.sizeBytes} bytes</button>) : (<button>提交！</button>) }
        </Form>
    );
}

function ResourcesTable({ id, files, user }: { id: string, files: { name: string, sizeBytes: number }[] | null, user: User | null }) {
    const gameElements: ReactElement[] = [];
    if (files && files?.forEach && user) {
        files.forEach(e => {
            gameElements.push((
                <tr key={e.name}>
                    <th><a href={`/api/problems/${id}/resources/${encodeURIComponent(e.name)}`} download>{ e.name }</a></th>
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
function LadderTable({ ladder, user }: { ladder: Ladder | null, user: null | {
    id: number,
    username: string,
    isAdmin: boolean
}}) {
    const items = ladder?.items;
    const ladderElements: ReactElement[] = [];
    if (items?.forEach) {
        items.forEach(e => {
            let LayoutMe = ({v} : { v: string}) => (<>{v}</>);
            if (e.username === user?.username) LayoutMe = ({v} : { v: string}) => (<b>{v}</b>); 
            ladderElements.push((
                <tr key={e.username}>
                    <th><LayoutMe v={`${e.rank}`} /></th>
                    <th><LayoutMe v={`${e.username}`} /></th>
                    <th><LayoutMe v={`${e.rating}`} /></th>
                    <th><LayoutMe v={`${(e.wins * 100 / (e.wins + e.draws + e.losses)).toFixed(2)}%`} /></th>
                    <th><LayoutMe v={`${(e.draws * 100 / (e.wins + e.draws + e.losses)).toFixed(2)}%`} /></th>
                    <th><LayoutMe v={`${e.gamesPlayed}`} /></th>
                    <th><LayoutMe v={`${new Date(e.lastGameAt).toLocaleString()}`} /></th>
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

function deltaString(delta: number) {
    return delta > 0 ? `+${delta}` : `${delta}`;
}
function MiniGamesTable({ games, user }: { games: Game[] | null, user: User | null }) {
    const gameElements: ReactElement[] = [];
    if (games && games?.forEach && user) {
        games.forEach(e => {
            const [opponent, before, after, result] = e.playerA === user.username ? [ e.playerB, e.ratingABefore, e.ratingAAfter, e.result === 'a_win' ] : [ e.playerA, e.ratingBBefore, e.ratingBAfter, e.result === 'b_win' ];
            const delta = after - before;
            
            let resultElement, deltaElement;
            if (e.result !== 'a_win' && e.result !== 'b_win') {
                resultElement = <b>{ e.result }</b>;
                deltaElement = <></>;
            } else {
                resultElement = result ? (<b className="color-green">win</b>) : (<b className="color-red">lose</b>);
                deltaElement  = result ? (<b className="color-green">{deltaString(delta)}</b>) : (<b className="color-red">{deltaString(delta)}</b>);
            }

            gameElements.push((
                <tr key={ e.finishedAt }>
                    <th>{ resultElement }</th>
                    <th>{ opponent }</th>
                    <th>{ deltaElement }</th>
                    <th>{ after }</th>
                    <th>{ `${new Date(e.finishedAt).toLocaleString()}` }</th>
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
                    <th>Δ</th>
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
function GamesTable({ games }: { games: Game[] | null }) {
    const gameElements: ReactElement[] = [];
    if (games && games?.forEach) {
        games.forEach(e => {
            function RatingElement({ before, after }: { before: number, after: number}) {
                const delta = after - before, deltaStr = deltaString(delta);
                return (
                    delta === 0 ? (<b>{after} ({deltaStr})</b>) :
                    (
                        delta > 0 ? 
                        (<b className="color-green">{after} ({deltaStr})</b>) : 
                        (<b className="color-red">{after} ({deltaStr})</b>)
                    )

                )
            } 
            gameElements.push((
                <tr key={ e.finishedAt }>
                    <th>{ e.recordId }</th>
                    <th>{ e.result }</th>
                    <th>{ e.playerA }</th>
                    <th><RatingElement before={e.ratingABefore} after={e.ratingAAfter} /></th>
                    <th>{ e.playerB }</th>
                    <th><RatingElement before={e.ratingBBefore} after={e.ratingBAfter} /></th>
                    <th>{ `${new Date(e.finishedAt).toLocaleString()}` }</th>
                </tr>
            ));
        });
    }
    return (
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
            out.submission = await api.problems_id_tracks_id_submission(id, trackId).then(e => e.json());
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
    // console.log(data);

    useEffect(() => {
        let cancelled = false;
        let timer: number;
        
        const poll = async () => {
            try {
                const obj = await upgradeLive(params.id ?? '', base, status, tracks[track].id);
                setLive(prev => JSON.stringify(obj) === JSON.stringify(prev) ? prev : obj);
            } catch {
                cancelled = true;
            }
            if (!cancelled) {
                timer = window.setTimeout(poll, 5000);
            }
        };

        timer = window.setTimeout(poll, 0);
        return () => { cancelled = true; clearTimeout(timer); }
    }, [status, track]);

    if (!params.id) return <h1>?</h1>;
    return (
        <>
            <div className="container">
                <h2>{ base.problem.title }</h2>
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
                            <MiniGamesTable games={ live?.games?.items ?? null } user={ base.user } />
                            <hr />
                            <MatchRouter submission={ live?.submission ?? null } match={ live?.match ?? null } actionData={ actionData } track={ tracks[track].id }></MatchRouter>
                            <hr />
                            <SubmitRouter user={ base.user } actionData={ actionData } track={ tracks[track].id } />
                            <hr />
                            <h4>Resources</h4>
                            <ResourcesTable id={ params.id } files={ base.files } user={ base.user } />
                        </div>
                    </div>
                ), (
                    <div className="container">
                        <LadderTable ladder={ live?.ladder ?? null } user={ base.user }></LadderTable>
                    </div>
                ), (
                    <div className="container">
                        <GamesTable games={ live.games?.items ?? null } />
                    </div>
                )][status]
            }
        </>
    )
}