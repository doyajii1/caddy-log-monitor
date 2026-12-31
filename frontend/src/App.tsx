import { useCallback, useEffect, useState, type SyntheticEvent } from "react";
import {
  Alert, AppBar, Box, Button, Container, IconButton, Snackbar, Stack, Tab, Tabs, Toolbar, Tooltip,
  Typography,
} from "@mui/material";
import RefreshIcon from "@mui/icons-material/Refresh";
import LogoutIcon from "@mui/icons-material/Logout";
import { api, type AppStatus } from "./api";
import Login from "./Login";
import IpTable from "./IpTable";
import BlocksList from "./BlocksList";
import { fmtAgo } from "./format";

type Tab = "ips" | "blocks";

export default function App() {
  const [authed, setAuthed] = useState<boolean | null>(null);
  const [tab, setTab] = useState<Tab>("ips");
  const [refreshKey, setRefreshKey] = useState(0);
  const [status, setStatus] = useState<AppStatus | null>(null);
  const [banner, setBanner] = useState<string | null>(null);
  const [toast, setToast] = useState<{ text: string; severity: "success" | "error" } | null>(null);

  const bump = useCallback(() => setRefreshKey((k) => k + 1), []);

  const showError = useCallback((message: string) => setToast({ text: message, severity: "error" }), []);
  const showNotice = useCallback((message: string) => setToast({ text: message, severity: "success" }), []);

  const loadStatus = useCallback(() => {
    api.status().then(setStatus).catch(() => undefined);
  }, []);

  // Session check on load, and sign-out whenever any call reports 401.
  useEffect(() => {
    api.session().then((s) => setAuthed(s.authenticated)).catch(() => setAuthed(false));
    const onUnauth = () => setAuthed(false);
    window.addEventListener("clm:unauthorized", onUnauth);
    return () => window.removeEventListener("clm:unauthorized", onUnauth);
  }, []);

  // Status poll: drives the banner.
  useEffect(() => {
    if (!authed) return;
    loadStatus();
    const t = setInterval(loadStatus, 30_000);
    return () => clearInterval(t);
  }, [authed, loadStatus]);

  // Compute the banner from the status document.
  useEffect(() => {
    if (!status) {
      setBanner(null);
      return;
    }
    const problems: string[] = [];
    if (status.last_error) problems.push(`Log polling failed: ${status.last_error}`);
    if (status.last_block_error) problems.push(`Last block change was rolled back: ${status.last_block_error.message}`);
    if (status.reload_file?.status === "error") problems.push(`Caddy reported an error: ${status.reload_file.message ?? "unknown"}`);
    setBanner(problems.length ? problems.join(" · ") : null);
  }, [status]);

  async function refreshNow() {
    try {
      await api.refresh();
      showNotice("Log refresh started");
      // The poll runs in the background; reload the table and status once it has had time.
      setTimeout(() => { bump(); loadStatus(); }, 1500);
    } catch (e) {
      showError(e instanceof Error ? e.message : "Refresh failed");
    }
  }

  async function logout() {
    await api.logout().catch(() => undefined);
    setAuthed(false);
  }

  if (authed === null) return null;
  if (!authed) {
    return <Login onSuccess={() => { setAuthed(true); bump(); }} />;
  }

  const onTab = (_: SyntheticEvent, v: Tab) => setTab(v);

  return (
    <Box sx={{ minHeight: "100vh", bgcolor: "background.default" }}>
      <AppBar position="sticky" color="inherit" elevation={0} sx={{ borderBottom: 1, borderColor: "divider" }}>
        <Toolbar sx={{ gap: 1 }}>
          <Typography variant="h6" component="h1" sx={{ flexGrow: 1, fontSize: { xs: "1rem", sm: "1.25rem" } }}>
            Caddy Log Monitor
          </Typography>
          <Tooltip title={status?.last_poll ? `Last poll ${fmtAgo(status.last_poll)}` : "No poll yet"}>
            <Typography variant="body2" color="text.secondary" sx={{ display: { xs: "none", sm: "block" } }}>
              {status?.last_poll ? `Polled ${fmtAgo(status.last_poll)}` : ""}
            </Typography>
          </Tooltip>
          <Button startIcon={<RefreshIcon />} onClick={refreshNow} size="small" variant="outlined">
            Refresh now
          </Button>
          <Tooltip title="Sign out">
            <IconButton aria-label="Sign out" onClick={logout}><LogoutIcon /></IconButton>
          </Tooltip>
        </Toolbar>
        <Container maxWidth="xl" sx={{ px: { xs: 2, sm: 3 } }}>
          <Tabs value={tab} onChange={onTab} aria-label="Views">
            <Tab value="ips" label="IPs" />
            <Tab value="blocks" label="Blocked" />
          </Tabs>
        </Container>
      </AppBar>

      <Container maxWidth="xl" sx={{ py: 2, px: { xs: 2, sm: 3 } }}>
        <Stack spacing={2}>
          {banner && <Alert severity="error" role="alert">{banner}</Alert>}
          {status && status.bad_lines > 0 && (
            <Typography variant="caption" color="text.secondary">
              {status.bad_lines} malformed log line{status.bad_lines === 1 ? "" : "s"} skipped so far.
            </Typography>
          )}
          {tab === "ips" ? (
            <IpTable refreshKey={refreshKey} onChanged={() => { bump(); loadStatus(); }}
              onError={showError} onNotice={showNotice} />
          ) : (
            <BlocksList refreshKey={refreshKey} onChanged={() => { bump(); loadStatus(); }}
              onError={showError} onNotice={showNotice} />
          )}
        </Stack>
      </Container>

      <Snackbar open={toast !== null} autoHideDuration={toast?.severity === "error" ? 8000 : 4000}
        onClose={() => setToast(null)} anchorOrigin={{ vertical: "bottom", horizontal: "center" }}>
        {toast ? (
          <Alert severity={toast.severity} variant="filled" onClose={() => setToast(null)} sx={{ width: "100%" }}>
            {toast.text}
          </Alert>
        ) : <span />}
      </Snackbar>
    </Box>
  );
}
