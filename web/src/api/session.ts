import { createContext, redirect, RouterContextProvider,  } from "react-router";
import { api } from './client.js';

/** 一个已登录的账号。 */
export type Account = {
    id: number,
    username: string,
    isAdmin: boolean
};

/** `GET /api/auth/me` 的形状；未登录时 `user` 是 null。 */
export type Session = {
    user: null | Account
};
export const authContext = createContext<Session>({ user: null });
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
