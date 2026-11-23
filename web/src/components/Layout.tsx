import { Outlet, Link, useLoaderData, Form } from 'react-router';


function AuthPanel({ currentState }: { currentState: null | { username: string }}) {
    return currentState ? (
        <><Form method='post' action='/logout'><button className='secondary outline'>{currentState.username} · Logout</button></Form></>
    ) : (
        <Link to='/login'>Login / Register</Link>
    );
}

export default function Layout() {
    const data = useLoaderData();
    // console.log(data);

    return (
        <>
            <header className='container header'>
                <nav>
                    <ul><li><Link to='/'><strong className='site-title'>Heurena</strong></Link></li></ul>
                    <ul><li><Link to='/problem'>Problems</Link></li></ul>
                    <ul><li><AuthPanel currentState={data.user} /></li></ul>
                </nav>
            </header>
            <hr className='header-rule' />
            <main> <Outlet /> </main>
            <hr />
            <footer className='container center'><small>2026 · By Fatalis</small></footer>
        </>
    )
}