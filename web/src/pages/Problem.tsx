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
    finishedAt: string,
    opponent: string,
    result: string,
    ratingBefore: number,
    ratingAfter: number,
    delta: number
};

function MatchRouter({ submission, match, actionData }: { submission: Submission | null, match: Match | null, actionData: { type: 'match', data: { match: Match } } }) {
    if (actionData?.type && actionData.type === 'match') {
        return (
            <Form><button disabled> { `匹配成功！${actionData.data.match.id}` }</button></Form>
        );
    }
    if (!match) {
        if (!submission) return (
            <Form><button disabled>尚未提交，请提交你的代码后再匹配...</button></Form>
        );
        else if (submission.frozen) return (
            <Form><button disabled>代码已冻结，请提交你的代码后再匹配...</button></Form>
        );
        else return (
            <Form method="post" action={ `.` }><button>开始匹配！</button></Form>
        ) 
    }
    return <Form><button disabled>{ match.startedAt ? `正在队列中`: `正在对战中 ${match.gamesCompleted} / ${match.gamesTarget}` }</button></Form>
}

function GamesTable({ games }: { games: Game[] | null }) {
    if (games === null) games = [];
    const gameElements: ReactElement[] = [];
    games.forEach(e => {
        gameElements.push((
            <tr>
                <th>{ e.result }</th>
                <th>{ e.opponent }</th>
                <th>{ e.delta > 0 ? `+${e.delta}` : e.delta }</th>
                <th>{ e.ratingAfter }</th>
                <th>{ e.finishedAt }</th>
            </tr>
        ));
    });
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

function SubmitRouter({ user, actionData }: {
    user: null | {
        id: number,
        username: string,
        isAdmin: boolean
    },
    actionData?: {
        type: string
        data: {
            id: number,
            sizeBytes: number,
        }
    }
}) {
    if (!user) return (<b>请先登录</b>);
    return (
        <Form method="post" action='.'>
            <textarea maxLength={262144} name='code' placeholder="Put your code here..." required></textarea>
            { actionData?.type === 'submit' ? (<button disabled>代码已提交 - {actionData.data.sizeBytes} bytes</button>) : (<button>提交！</button>) }
        </Form>
    );
}

function ResourcesTable({ id, files, user }: { id: string, files: { name: string, sizeBytes: number }[] | null, user: null | {
        id: number,
        username: string,
        isAdmin: boolean
    }, }) {
    if (files === null || !user) files = [];
    const gameElements: ReactElement[] = [];
    files.forEach(e => {
        gameElements.push((
            <tr>
                <th><a href={`/api/problems/${id}/resources/${encodeURIComponent(e.name)}`} download>{ e.name }</a></th>
                <th>{e.sizeBytes}</th>
            </tr>
        ));
    });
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

function LadderTable({ ladder, user }: { ladder: {
    status: string,
    items: { rank: number, username: string, rating: number, gamesPlayed: number }[],
}, user: null | {
    id: number,
    username: string,
    isAdmin: boolean
}}) {
    let items = ladder.items;
    if (items === null) items = [];
    const ladderElements: ReactElement[] = [];
    items.forEach(e => {
        let LayoutMe = ({v} : { v: string}) => (<>{v}</>);
        if (e.username === user?.username) LayoutMe = ({v} : { v: string}) => (<b>{v}</b>); 
        ladderElements.push((
            <tr>
                <th><LayoutMe v={`${e.rank}`} /></th>
                <th><LayoutMe v={`${e.username}`} /></th>
                <th><LayoutMe v={`${e.rating}`} /></th>
                <th><LayoutMe v={`${e.gamesPlayed}`} /></th>
            </tr>
        ));
    });
    return (
        <table className='Ladder-table'>
            <thead>
                <tr>
                    <th>Rank</th>
                    <th>Name</th>
                    <th>Rating</th>
                    <th>Total Played Games</th>
                </tr>
            </thead>
            <tbody>
                { ladderElements }
            </tbody>
        </table>
    );
}

export default function Problem() {
    const initData = useLoaderData();
    const actionData = useActionData();
    const params = useParams();

    const [status, setStatus] = useState(false);
    const [data, setData] = useState(initData);
    
    useEffect(() => {
        let cancelled = false;
        let timer: number;
        
        const poll = async () => {
            try {
                const json = { problem: await api.problems_id(params.id ?? ''), user: data.user, files: data.files,
                    ladder: await api.problems_id_ladder(params.id ?? '')};
                if (JSON.stringify(json) !== JSON.stringify(data)) setData(json);
            } catch {
                cancelled = true;
            }
            if (!cancelled) {
                timer = window.setTimeout(poll, 3000);
            }
        };
        timer = window.setTimeout(poll, 3000);
        return () => { cancelled = true; clearTimeout(timer); }
    });

    if (!params.id) return <h1>?</h1>;
    return (
        <>
            <div className="container">
                <h2>{ data.problem.title }</h2>
                <section className='container cluster'>
                    <button className='tag' onClick={() => { setStatus(!status); }}> { status ? 'Ladder' : 'Description' } </button>
                    <div className='tag'>{ data.problem.status }</div>
                    <div className='tag'>{ data.problem.endsAt }</div>
                </section>
            </div>
            <hr />
            {
                status ? (
                    <div className="container">
                        <LadderTable ladder={ data.ladder } user={ data.user }></LadderTable>
                    </div>
                ) : (
                    <div className="container lr-container">
                        <div className="left-container">
                            <MarkdownView content={ data.problem.statement }/>
                        </div>
                        <div className="right-container">
                            <MatchRouter submission={ data.problem.mySubmission } match={ data.problem.myMatch } actionData={ actionData }></MatchRouter>
                            <hr />
                            <h4>Games</h4>
                            <GamesTable games={ data.problem.myGames } />
                            <hr />
                            <h4>Resources</h4>
                            <ResourcesTable id={params.id} files={ data.files } user={ data.user } />
                            <hr />
                            <SubmitRouter user={ data.user } actionData={ actionData } />
                        </div>
                    </div>
                )
            }
        </>
    )
}