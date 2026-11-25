import { createContext, redirect, RouterContextProvider, type Params,  } from "react-router";
import { api } from './client.js';

export type User = {
    user: null | {
        id: number,
        username: string,
        isAdmin: boolean
    }
};
export const authContext = createContext<User>({ user: null });
export async function authMiddleware({ context }: { context: Readonly<RouterContextProvider> }) {
    const me = await api.auth_me().then(e => e.json());
    context.set(authContext, me);
}

export async function loadAuthContext({ context }: { context: RouterContextProvider }) {
    return context.get(authContext);
}

export async function loadLoginRedirect({ context }: { context: RouterContextProvider }) {
    if (context.get(authContext).user) return redirect('/');
    return context.get(authContext);
}

export async function loadProblemList({ context }: { context: RouterContextProvider }) {
    const json = await api.problems().then(e => e.json());
    return { ...json, ...context.get(authContext) };
}

export async function loadProblem({ params, context }: { params: Params, context: RouterContextProvider }) {
    const { id } = params;
    const problem = await api.problems_id(id ?? '').then(e => e.json());
    const files = context.get(authContext).user ? await api.problems_id_resources(id ?? '').then(e => e.json()) : {};

    return { problem: problem, ...context.get(authContext), ...files };
}

export async function loadRecord({ params, context }: { params: Params, context: RouterContextProvider }) {
    if (!context.get(authContext).user) return redirect('/NotLoginError');
    const { id, rid } = params;
    if (!id || !rid) return redirect('/');
    const record = await api.problems_id_record_rid(id, rid).then(e=>e.json());
    const problem = await api.problems_id(id).then(e=>e.json());
    const render = await api.problems_id_viewjs(id).catch(() => null);
    return { record: record, problem: problem, ...context.get(authContext), render: render };
}

export async function loadSubmission({ params, context }: { params: Params, context: RouterContextProvider }) {
    if (!context.get(authContext).user) return redirect('/NotLoginError');
    const { id, sid } = params;
    if (!id || !sid) return { ...context.get(authContext) };
    return { ...context.get(authContext), submission: { ...(await api.problems_id_submission_sid(id, sid).then(e=>e.json())) }, sid: sid, id: id };
}