import { redirect } from "react-router";
import { api } from "../api/client";

export async function actionLogout() {
    await api.auth_logout();
    return redirect('/');
}