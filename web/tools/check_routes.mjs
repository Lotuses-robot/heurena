/**
 * Drive headless Chrome over CDP and report what each route renders.
 *
 * Why not `curl`: this is a single-page app. Every path answers 200 with the
 * same `index.html`; the routing, the loader and the render all happen in the
 * browser. A route can be broken -- a throw in a loader, a bad `useLoaderData`
 * shape -- and curl would never see it.
 *
 * No dependencies: Node 22+ has a WebSocket client, and CDP is JSON over one.
 *
 *     node tools/check_routes.mjs
 */
import { spawn } from 'node:child_process';
import { existsSync } from 'node:fs';
import { setTimeout as sleep } from 'node:timers/promises';

const CHROME = process.env.CHROME ?? [
    'google-chrome-stable',
    'google-chrome',
    'chromium',
    'chromium-browser',
    'C:/Program Files/Google/Chrome/Application/chrome.exe',
].find((c) => c.includes('/') ? existsSync(c) : true);
const PORT = 9333;
const BASE = process.env.BASE ?? 'http://127.0.0.1:5173';

const ROUTES = [
    // [path, what must appear in the rendered text]
    //
    // The shape under test: the track is a path segment, `history` is a
    // static segment after it, the person is a query parameter.
    ['/problem', '五子棋'],
    ['/problem/gomoku', 'Ladder'],            // redirects to the first track
    ['/problem/gomoku/ai', 'Ladder'],
    ['/problem/gomoku/human', 'Ladder'],
    // History is behind the login gate; logged out, every variant must
    // render the gate rather than throw in a loader.
    ['/problem/gomoku/ai/history', 'Log in to see match history'],
    ['/problem/gomoku/human/history', 'Log in to see match history'],
    ['/problem/gomoku/human/history?user=why', 'Log in to see match history'],
    // Both track tabs must be on the page: they are the design, not a menu.
    ['/problem/gomoku/ai', '人类赛道'],
    // An unknown track must not 404 -- the loader sends it to the first one.
    ['/problem/gomoku/nonsense', 'Ladder'],
];

function launch() {
    const proc = spawn(CHROME, [
        `--remote-debugging-port=${PORT}`,
        '--headless=new',
        '--disable-gpu',
        '--no-first-run',
        '--user-data-dir=/tmp/chrome-route-check',
        'about:blank',
    ], { stdio: 'ignore' });
    return proc;
}

async function targetUrl() {
    for (let i = 0; i < 40; i += 1) {
        try {
            const res = await fetch(`http://127.0.0.1:${PORT}/json/version`);
            if (res.ok) {
                const info = await res.json();
                return info.webSocketDebuggerUrl;
            }
        } catch { /* not up yet */ }
        await sleep(250);
    }
    throw new Error('chrome did not expose a debugging endpoint');
}

class Cdp {
    constructor(ws) {
        this.ws = ws;
        this.id = 0;
        this.pending = new Map();
        this.events = [];
        ws.addEventListener('message', (ev) => {
            const msg = JSON.parse(ev.data);
            if (msg.id && this.pending.has(msg.id)) {
                const { resolve, reject } = this.pending.get(msg.id);
                this.pending.delete(msg.id);
                msg.error ? reject(new Error(JSON.stringify(msg.error))) : resolve(msg.result);
            } else if (msg.method) {
                this.events.push(msg);
            }
        });
    }
    send(method, params = {}, sessionId) {
        this.id += 1;
        const id = this.id;
        const payload = { id, method, params };
        if (sessionId) payload.sessionId = sessionId;
        this.ws.send(JSON.stringify(payload));
        return new Promise((resolve, reject) => this.pending.set(id, { resolve, reject }));
    }
}

async function main() {
    const chrome = launch();
    let failures = 0;
    try {
        const wsUrl = await targetUrl();
        const ws = new WebSocket(wsUrl);
        await new Promise((res, rej) => {
            ws.addEventListener('open', res, { once: true });
            ws.addEventListener('error', rej, { once: true });
        });
        const cdp = new Cdp(ws);

        const { targetId } = await cdp.send('Target.createTarget', { url: 'about:blank' });
        const { sessionId } = await cdp.send('Target.attachToTarget', { targetId, flatten: true });

        await cdp.send('Runtime.enable', {}, sessionId);
        await cdp.send('Page.enable', {}, sessionId);

        for (const [path, needle] of ROUTES) {
            cdp.events.length = 0;
            await cdp.send('Page.navigate', { url: BASE + path }, sessionId);
            // Wait for the loader + render. A fixed sleep is crude but this is
            // a local dev server and the alternative is a mutation observer
            // for a text node that may legitimately never appear.
            await sleep(2500);

            const { result } = await cdp.send('Runtime.evaluate', {
                expression: 'document.body.innerText',
                returnByValue: true,
            }, sessionId);
            const text = result?.value ?? '';

            const errors = cdp.events
                .filter(e => e.method === 'Runtime.exceptionThrown')
                .map(e => e.params.exceptionDetails?.exception?.description
                          ?? e.params.exceptionDetails?.text
                          ?? 'exception');
            const consoleErrors = cdp.events
                .filter(e => e.method === 'Runtime.consoleAPICalled'
                          && e.params.type === 'error')
                .map(e => e.params.args.map(a => a.value ?? a.description ?? '').join(' '));

            const found = text.includes(needle);
            const clean = errors.length === 0 && consoleErrors.length === 0;
            if (!found || !clean) {
                failures += 1;
                console.log(`  FAIL ${path}`);
                if (!found) console.log(`       missing ${JSON.stringify(needle)}`);
                for (const e of errors) console.log(`       exception: ${e.split('\n')[0]}`);
                for (const e of consoleErrors) console.log(`       console.error: ${e}`);
                console.log(`       text: ${JSON.stringify(text.slice(0, 200))}`);
            } else {
                console.log(`  ok   ${path}`);
            }
        }

        ws.close();
    } finally {
        chrome.kill();
    }

    console.log();
    if (failures > 0) {
        console.log(`${failures} route(s) failed`);
        process.exitCode = 1;
    } else {
        console.log('all routes rendered with no console errors');
    }
}

main().catch((e) => {
    console.error(e);
    process.exitCode = 1;
});