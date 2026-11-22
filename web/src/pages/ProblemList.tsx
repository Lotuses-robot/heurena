import type { ReactElement } from "react";
import { Link, useLoaderData } from "react-router";
import type { ProblemListResponse } from "../api/types";

export default function ProblemList() {
    const data = useLoaderData<ProblemListResponse>();
    const tbody: ReactElement[] = [];
    data.items.forEach((e) => {
        tbody.push((
            <tr key={e.id}>
                <td><b>{e.id}</b></td>
                <td><Link to={`/problem/${e.id}`}>{e.title}</Link></td>
                <td>{e.status}</td>
                <td>{e.endsAt}</td>
            </tr>
        ))
    });

    return (
        <table className="container">
            <thead>
                <tr>
                    <th>Id</th>
                    <th>Title</th>
                    <th>Status</th>
                    <th>Ends At</th>
                </tr>
            </thead>
            <tbody>
                {tbody}
            </tbody>
        </table>
    );
}