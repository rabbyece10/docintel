import { NavLink, Route, Routes } from "react-router";
import { KeyPrompt } from "./components/KeyPrompt";
import { CrossCheckPage } from "./pages/CrossCheckPage";
import { DocumentPage } from "./pages/DocumentPage";
import { DocumentsPage } from "./pages/DocumentsPage";
import { SearchPage } from "./pages/SearchPage";

export function App() {
  return (
    <>
      <header className="topbar">
        <strong className="brand">Document desk</strong>
        <nav aria-label="Main">
          <NavLink to="/" end>
            Documents
          </NavLink>
          <NavLink to="/search">Search</NavLink>
          <NavLink to="/cross-check">Cross-check</NavLink>
        </nav>
      </header>
      <main>
        <Routes>
          <Route path="/" element={<DocumentsPage />} />
          <Route path="/documents/:documentId" element={<DocumentPage />} />
          <Route path="/search" element={<SearchPage />} />
          <Route path="/cross-check" element={<CrossCheckPage />} />
          <Route path="*" element={<p className="empty">This page does not exist.</p>} />
        </Routes>
      </main>
      <KeyPrompt />
    </>
  );
}
