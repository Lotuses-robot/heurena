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