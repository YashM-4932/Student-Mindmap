import { useCallback, useState } from "react";
import { Link, Navigate, useNavigate, useParams } from "react-router-dom";
import DrillDrawer from "../components/dashboard/DrillDrawer.jsx";
import PerformanceDashboard from "../components/dashboard/PerformanceDashboard.jsx";
import { Empty, ErrorNote, isMissingTest, Loading, MissingTest, NeedStudent } from "../components/ui.jsx";
import { useApi } from "../hooks/useApi.js";
import { api } from "../services/api.js";
import { useStudent } from "../state/student.jsx";

/** /overview → latest test; /overview/:aid → that test. */
export default function PerformanceDashboardPage() {
  const { aid } = useParams();
  const { current } = useStudent();
  const navigate = useNavigate();
  const sittings = useApi(() => api.sittings(current), [current], { skip: !current || !!aid });
  const dash = useApi(() => api.dashboard(current, aid), [current, aid], { skip: !current || !aid });
  const [drawer, setDrawer] = useState(null); // { card, focus }

  const close = useCallback(() => setDrawer(null), []);
  const openCard = useCallback((card) => {
    if (card === "overall_mindmap") navigate("/mindmap");
    else setDrawer({ card, focus: null });
  }, [navigate]);
  const openQuestion = useCallback((qid) => setDrawer({ card: "questionwise", focus: qid }), []);

  if (!current) return <NeedStudent />;

  if (!aid) {
    if (sittings.loading) return <Loading />;
    if (sittings.error) return <ErrorNote error={sittings.error} />;
    const list = sittings.data || [];
    if (!list.length) {
      return (
        <Empty title="No tests yet" action={<Link className="button" to="/upload">Upload a test</Link>}>
          Take or upload a mock test to see its overview.
        </Empty>
      );
    }
    const latest = [...list].sort((a, b) => new Date(b.taken_at) - new Date(a.taken_at))[0];
    return <Navigate replace to={`/overview/${encodeURIComponent(latest.assessment_id)}`} />;
  }

  if (isMissingTest(dash.error)) return <MissingTest id={aid} />;
  if (dash.error) return <ErrorNote error={dash.error} />;
  // After /overview redirects here, the first render still has the skipped (empty) state,
  // before the fetch for this test has started.
  if (dash.loading || !dash.data) return <Loading what="Loading overview" />;

  return (
    <>
      <PerformanceDashboard
        data={dash.data}
        onBack={() => navigate(`/reports/${encodeURIComponent(aid)}`)}
        onOpenCard={openCard}
        onOpenStrategy={() => navigate("/strategy")}
      />
      {drawer ? (
        <DrillDrawer data={dash.data} card={drawer.card} focus={drawer.focus} onClose={close} onQuestion={openQuestion} />
      ) : null}
    </>
  );
}
