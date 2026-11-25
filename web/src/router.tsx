import { createBrowserRouter } from "react-router";

import Layout from "./components/Layout.js";
import NotFound from "./pages/NotFound.js";
import Main from "./pages/Main.js";
import Login from "./pages/Login.js";
import Register from "./pages/Register.js";
import ProblemList from "./pages/ProblemList.js";
import Problem from "./pages/Problem.js";
import History from "./pages/History.js";
import Record from "./pages/Record.js";
import Submission from "./pages/Submission.js";

import { authMiddleware, loadAuthContext, loadHistory, loadLoginRedirect, loadProblem, loadProblemList, loadProblemRedirect, loadRecord, loadSubmission } from "./api/context.js";

import { actionLogin } from "./pages/Login.action.js";
import { actionLogout } from "./pages/Logout.action.js";
import { actionProblem } from "./pages/Problem.action.js";
import { actionRegister } from "./pages/Register.action.js";

export const router = createBrowserRouter([
    {
        path: '/',
        middleware: [authMiddleware],
        loader: loadAuthContext,
        element: <Layout />,
        children: [
            { index: true, element: <Main /> },
            { path: 'problem', loader: loadProblemList, element: <ProblemList /> },
            {
                path: 'problem/:id',
                children: [
                    { path: 'record/:rid', loader: loadRecord, element: <Record /> },
                    { path: 'submission/:sid', loader: loadSubmission, element: <Submission /> },
                    { path: ':track/history', loader: loadHistory, element: <History /> },
                    { path: ':track', loader: loadProblem, element: <Problem />, action: actionProblem, },
                    { index: true, loader: loadProblemRedirect },
                ]
            },

            { path: 'login', loader: loadLoginRedirect, element: <Login />, action: actionLogin },
            { path: 'register', loader: loadLoginRedirect, element: <Register />, action: actionRegister },
            { path: 'logout', action: actionLogout },
            { path: '*', element: <NotFound /> },
        ]
    },
])