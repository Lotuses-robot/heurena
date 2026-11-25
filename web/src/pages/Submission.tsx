import { useLoaderData } from "react-router";
import { roundTo } from "./Utils";
import type { ReactElement } from "react";
import { TableRow } from "../components/Utils";

type Submission = {
    submissionId: number,
    username: string,
    track: string,
    codeHash: string,
    language: string,
    sizeBytes: number,
    submittedAt: string,
    isActive: true,
    frozen: false,
    games: number,
    outcomes: {
        win: number,
        loss: number,
        draw: number,
        violation: number,
        no_contest: number
    },
    tags: object,
    firstGameAt: string,
    lastGameAt: string,
    gamesOnRecord: number,
    code?: string
};

function Group({ data }: { data: object }) {
    const elements: ReactElement[] = [];
    for (const [key, count] of Object.entries(data)) {
        elements.push(<TableRow a={ key } b = { count } />);
    }
    return (<>{elements}</>);
}

export default function Submisison() {
    const { submission, id, sid } = useLoaderData() as { submission: Submission, id: string, sid: string };
    
    if (!submission) return <h2>No submission</h2>;
    
    return (
        <div className="container">
            <h1> { id } - { submission.track } · {submission.username} </h1>
            <div className="container lr-container">
                <div className="left-container">
                    <h2> Reasons </h2>
                    <table className="big-table">
                        <tbody>
                            <Group data = {submission.outcomes} />
                        </tbody>
                    </table>
                    <h2> Tags </h2>
                    <table className="big-table">
                        <tbody>
                            <Group data = {submission.tags} />
                        </tbody>
                    </table>
                </div>
                <div className="right-container">
                    <h2> Information </h2>
                    <table className="big-table">
                        <tbody>
                            <TableRow a='Sid' b={ sid } />
                            <TableRow a='By' b={ submission.username } />
                            <TableRow a='Status' b={ submission.isActive ? 'Active' : 'Frozen' } />
                            <TableRow a='Total' b={ submission.games.toString() } />
                            <TableRow a='Language' b={ submission.language } />
                            <TableRow a='Hash' b={ submission.codeHash.substring(0, 14) } />
                            <TableRow a='Length' b={ submission.sizeBytes.toString() } />
                        </tbody>
                    </table>
                    <h2> Stats </h2>
                    <table className="big-table">
                        <tbody>
                            <TableRow a='W/L/D' b={ `${submission.outcomes.win}/${submission.outcomes.loss}/${submission.outcomes.draw}` } />
                            <TableRow a='Win Rate' b={ `${roundTo(100 * submission.outcomes.win / (submission.outcomes.win + submission.outcomes.loss + submission.outcomes.draw))}` } />
                            <TableRow a='First Game' b={ new Date(submission.firstGameAt).toLocaleString() } />
                            <TableRow a='Last Game' b={ new Date(submission.lastGameAt).toLocaleString() } />
                        </tbody>
                    </table>
                </div>
            </div>
            { submission?.code && (
                <div className="container">
                    <pre>
                        <code lang={ submission.language }>{ submission.code }</code>
                    </pre>
                </div>
            ) }
        </div>
    );
}

