import { useEffect, useState } from "react";
import {
  Alert, Dialog, DialogContent, DialogTitle, IconButton, Stack, Table, TableBody, TableCell,
  TableContainer, TableHead, TableRow, Typography, Paper,
} from "@mui/material";
import CloseIcon from "@mui/icons-material/Close";
import { api, type EventRow, type Range } from "./api";
import { fmtDuration, fmtTime } from "./format";

interface Props {
  ip: string | null;
  range: Range;
  onClose: () => void;
}

// Log content (URIs, user agents, hosts) is shown as text only. React escapes it;
// nothing here uses raw HTML.
export default function EventsDialog({ ip, range, onClose }: Props) {
  const [items, setItems] = useState<EventRow[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!ip) return;
    let live = true;
    setItems(null);
    setError(null);
    api
      .events(ip, range)
      .then((d) => live && setItems(d.items))
      .catch((e: Error) => live && setError(e.message));
    return () => {
      live = false;
    };
  }, [ip, range]);

  return (
    <Dialog open={ip !== null} onClose={onClose} fullWidth maxWidth="lg">
      <DialogTitle sx={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
        <span>Requests from <code>{ip}</code></span>
        <IconButton aria-label="Close" onClick={onClose}><CloseIcon /></IconButton>
      </DialogTitle>
      <DialogContent dividers>
        {error && <Alert severity="error">{error}</Alert>}
        {!error && items === null && <Typography color="text.secondary">Loading…</Typography>}
        {items?.length === 0 && <Typography color="text.secondary">No requests in this range.</Typography>}
        {items && items.length > 0 && (
          <Stack spacing={1}>
            <Typography variant="body2" color="text.secondary">
              Showing the {items.length} most recent requests. Query strings are not stored.
            </Typography>
            <Paper variant="outlined">
              <TableContainer sx={{ overflowX: "auto" }}>
                <Table size="small">
                  <TableHead>
                    <TableRow>
                      <TableCell>Time</TableCell>
                      <TableCell>Host</TableCell>
                      <TableCell>Method</TableCell>
                      <TableCell>Path</TableCell>
                      <TableCell align="right">Status</TableCell>
                      <TableCell align="right">Time taken</TableCell>
                      <TableCell align="right">Bytes</TableCell>
                      <TableCell>User agent</TableCell>
                    </TableRow>
                  </TableHead>
                  <TableBody>
                    {items.map((e, i) => (
                      <TableRow key={`${e.ts}-${i}`}>
                        <TableCell>{fmtTime(e.ts)}</TableCell>
                        <TableCell>{e.host}</TableCell>
                        <TableCell>{e.method}</TableCell>
                        <TableCell sx={{ fontFamily: "monospace", maxWidth: 360, overflow: "hidden", textOverflow: "ellipsis" }}>
                          {e.uri}
                        </TableCell>
                        <TableCell align="right" sx={{ color: e.status >= 500 ? "error.main" : e.status >= 400 ? "warning.main" : undefined }}>
                          {e.status}
                        </TableCell>
                        <TableCell align="right">{fmtDuration(e.duration)}</TableCell>
                        <TableCell align="right">{e.size}</TableCell>
                        <TableCell sx={{ maxWidth: 260, overflow: "hidden", textOverflow: "ellipsis" }} title={e.ua}>
                          {e.ua}
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </TableContainer>
            </Paper>
          </Stack>
        )}
      </DialogContent>
    </Dialog>
  );
}
