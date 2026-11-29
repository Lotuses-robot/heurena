import { createBrowserRouter } from "react-router";

// ── 页面 ────────────────────────────────────────────────────────────────────
import Layout from "./ui/Layout.js";
import Main from "./pages/Main.js";
import NotFound from "./pages/NotFound.js";
import Login from "./pages/Login.js";
import Register from "./pages/Register.js";
import ProblemList from "./pages/ProblemList.js";
import ProblemPage from "./problems/dispatch.js";
import VersusRecord from "./problems/versus/Record.js";
import VersusSubmission from "./problems/versus/Submission.js";
import EngineeringSubmissionPage from "./problems/engineering/Submission.js";
import VersusHistory from "./problems/versus/History.js";

// ── loader / middleware ─────────────────────────────────────────────────────
import {
    authMiddleware,
    loadAuthContext,
    loadLoginRedirect,
} from "./api/session.js";
import {
    loadProblemList,
    loadProblemRedirect,
    loadProblem,
} from "./problems/shared/loaders.js";
import {
    loadRecord,
    loadSubmission,
    loadHistory,
} from "./problems/versus/loaders.js";
import { loadEngineeringSubmission } from "./problems/engineering/loaders.js";

// ── action ──────────────────────────────────────────────────────────────────
import { actionLogin } from "./pages/Login.action.js";
import { actionLogout } from "./pages/Logout.action.js";
import { actionRegister } from "./pages/Register.action.js";
import { actionProblemPage } from "./problems/dispatch.action.js";

/**
 * 题目下的路由。带不带 `:track` 由服务端的资源归属决定：
 *
 * - versus 的对局和提交 id 全局唯一，不需要赛道段（L59）；
 * - engineering 没有「出战代码」，提交按（题目, 赛道）归属，带上赛道。
 *
 * 两条 `submission` 路由不会互相遮蔽：一条两段、一条三段，段数不同。
 */
const problemRoutes = [
    { path: ':track/history', loader: loadHistory, element: <VersusHistory /> },
    { path: 'record/:rid', loader: loadRecord, element: <VersusRecord /> },
    { path: 'submission/:sid', loader: loadSubmission, element: <VersusSubmission /> },
    {
        path: ':track/submission/:sid',
        loader: loadEngineeringSubmission,
        element: <EngineeringSubmissionPage />,
    },

    // 两种题型共用这个地址，`ProblemPage` 按 loader 给的 kind 分发。
    { path: ':track', loader: loadProblem, element: <ProblemPage />, action: actionProblemPage },

    { index: true, loader: loadProblemRedirect },
];

const routes = [
    {
        path: '/',
        middleware: [authMiddleware],
        loader: loadAuthContext,
        element: <Layout />,
        children: [
            { index: true, element: <Main /> },
            { path: 'problem', loader: loadProblemList, element: <ProblemList /> },
            { path: 'problem/:id', children: problemRoutes },

            { path: 'login', loader: loadLoginRedirect, element: <Login />, action: actionLogin },
            { path: 'register', loader: loadLoginRedirect, element: <Register />, action: actionRegister },
            { path: 'logout', action: actionLogout },
            { path: '*', element: <NotFound /> },
        ]
    },
];

export const router = createBrowserRouter(routes);
