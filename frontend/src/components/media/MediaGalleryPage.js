// RC90 WP-10 — the screen „Снимки“ (/photos): choose a project, see its gallery.
// ?project=<id> opens a project directly (links from the project screen).
import { useEffect, useState } from "react";
import { Images } from "lucide-react";
import { useTranslation } from "react-i18next";
import API from "@/lib/api";
import { useAuth } from "@/contexts/AuthContext";
import ProjectGallery from "./ProjectGallery";

function initialProject() {
  try {
    return new URLSearchParams(window.location.search).get("project") || "";
  } catch {
    return "";
  }
}

export default function MediaGalleryPage() {
  const { t } = useTranslation();
  const { user } = useAuth();
  const [projects, setProjects] = useState([]);
  const [projectId, setProjectId] = useState(initialProject);
  useEffect(() => {
    API.get("/projects").then((r) => setProjects(r.data.items || r.data || [])).catch(() => setProjects([]));
  }, []);
  return (
    <div className="space-y-4 p-4 md:p-6" data-testid="media-gallery-page">
      <header className="flex flex-wrap items-center gap-3">
        <Images className="h-5 w-5 text-primary" />
        <h1 className="text-lg font-semibold">{t("wp10.page.title", "Снимки и файлове")}</h1>
        <select className="ml-auto min-w-[14rem] rounded border border-border bg-background p-2 text-sm" value={projectId}
          onChange={(e) => setProjectId(e.target.value)} data-testid="media-gallery-project">
          <option value="">{t("wp10.page.pickProject", "Изберете обект…")}</option>
          {projects.map((p) => <option key={p.id} value={p.id}>{p.code ? `${p.code} — ` : ""}{p.name}</option>)}
        </select>
      </header>
      <ProjectGallery projectId={projectId} role={user && user.role} userId={user && user.id} />
    </div>
  );
}
