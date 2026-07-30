import { useEffect, useState } from "react";
import { HashRouter, Route, Routes } from "react-router-dom";
import { token } from "./api";
import { Layout } from "./components/Layout";
import { Login } from "./pages/Login";
import { Overview } from "./pages/Overview";
import { Keys } from "./pages/Keys";
import { Logs } from "./pages/Logs";
import { Cache } from "./pages/Cache";

export default function App() {
  const [authed, setAuthed] = useState(() => !!token.get());
  useEffect(() => {
    const onUnauthorized = () => setAuthed(false);
    window.addEventListener("prism-unauthorized", onUnauthorized);
    return () => window.removeEventListener("prism-unauthorized", onUnauthorized);
  }, []);

  if (!authed) return <Login onLogin={() => setAuthed(true)} />;
  return (
    <HashRouter>
      <Layout>
        <Routes>
          <Route path="/" element={<Overview />} />
          <Route path="/keys" element={<Keys />} />
          <Route path="/logs" element={<Logs />} />
          <Route path="/cache" element={<Cache />} />
        </Routes>
      </Layout>
    </HashRouter>
  );
}
