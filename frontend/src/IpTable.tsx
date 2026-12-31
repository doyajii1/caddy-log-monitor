import { useEffect, useMemo, useState } from "react";
import {
  Box, Button, Dialog, DialogActions, DialogContent, DialogContentText, DialogTitle,
  MenuItem, Paper, Stack, Table, TableBody, TableCell, TableContainer, TableHead, TablePagination,
  TableRow, TableSortLabel, TextField, Tooltip, Typography,
} from "@mui/material";
import { api, type IpPage, type IpQuery, type IpRow, type Range } from "./api";
import EventsDialog from "./EventsDialog";
import { fmtTime } from "./format";

type SortKey = IpQuery["sort"];

const COLUMNS: { key: SortKey | null; label: string; align?: "right" }[] = [
  { key: "ip", label: "IP" },
  { key: "hits", label: "Hits", align: "right" },
  { key: "first_seen", label: "First seen" },
  { key: "last_seen", label: "Last seen" },
  { key: "c4xx", label: "4xx", align: "right" },
  { key: "c5xx", label: "5xx", align: "right" },
  { key: null, label: "Hosts" },
  { key: null, label: "Block", align: "right" },
];

const RANGES: { value: Range; label: string }[] = [
  { value: "1h", label: "Last hour" },
  { value: "24h", label: "Last 24 hours" },
  { value: "7d", label: "Last 7 days" },
  { value: "30d", label: "Last 30 days" },
  { value: "all", label: "All retained" },
];

interface Props {
  refreshKey: number;
  onChanged: () => void;
  onError: (message: string) => void;
  onNotice: (message: string) => void;
}

export default function IpTable({ refreshKey, onChanged, onError, onNotice }: Props) {
  const [searchInput, setSearchInput] = useState("");
  const [query, setQuery] = useState<IpQuery>({
    q: "", range: "24h", sort: "last_seen", order: "desc", page: 1, page_size: 25,
  });
  const [data, setData] = useState<IpPage | null>(null);
  const [loading, setLoading] = useState(false);
  const [confirmIp, setConfirmIp] = useState<IpRow | null>(null);
  const [unblockRow, setUnblockRow] = useState<IpRow | null>(null);
  const [note, setNote] = useState("");
  const [pending, setPending] = useState<Set<string>>(new Set());
  const [eventsIp, setEventsIp] = useState<string | null>(null);

  // Debounce the search box.
  useEffect(() => {
    const t = setTimeout(() => {
      setQuery((q) => (q.q === searchInput.trim() ? q : { ...q, q: searchInput.trim(), page: 1 }));
    }, 300);
    return () => clearTimeout(t);
  }, [searchInput]);

  // Load the table. Ignore responses for superseded queries.
  useEffect(() => {
    let live = true;
    setLoading(true);
    api
      .ips(query)
      .then((d) => live && setData(d))
      .catch((e: Error) => live && onError(e.message))
      .finally(() => live && setLoading(false));
    return () => {
      live = false;
    };
    // onError is stable enough; reload only on query or explicit refresh.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [query, refreshKey]);

  const totalPages = useMemo(() => (data ? Math.max(1, Math.ceil(data.total / data.page_size)) : 1), [data]);

  function toggleSort(key: SortKey) {
    setQuery((q) =>
      q.sort === key
        ? { ...q, order: q.order === "asc" ? "desc" : "asc", page: 1 }
        : { ...q, sort: key, order: key === "ip" ? "asc" : "desc", page: 1 },
    );
  }

  async function doBlock(row: IpRow, blockNote: string) {
    setPending((p) => new Set(p).add(row.ip));
    try {
      await api.block(row.ip, blockNote);
      onNotice(`Blocked ${row.ip}`);
      onChanged();
    } catch (e) {
      onError(e instanceof Error ? e.message : "Block failed");
    } finally {
      setPending((p) => {
        const n = new Set(p);
        n.delete(row.ip);
        return n;
      });
    }
  }

  async function doUnblock(row: IpRow) {
    setPending((p) => new Set(p).add(row.ip));
    try {
      await api.unblock(row.blocked_by ?? row.ip);
      onNotice(`Unblocked ${row.blocked_by ?? row.ip}`);
      onChanged();
    } catch (e) {
      onError(e instanceof Error ? e.message : "Unblock failed");
    } finally {
      setPending((p) => {
        const n = new Set(p);
        n.delete(row.ip);
        return n;
      });
    }
  }

  return (
    <Stack spacing={2}>
      <Stack direction={{ xs: "column", sm: "row" }} spacing={1.5}>
        <TextField
          size="small"
          label="Search IP or host"
          value={searchInput}
          onChange={(e) => setSearchInput(e.target.value)}
          inputProps={{ maxLength: 128 }}
          sx={{ flex: 2 }}
        />
        <TextField
          select size="small" label="Time range" value={query.range}
          onChange={(e) => setQuery((q) => ({ ...q, range: e.target.value as Range, page: 1 }))}
          sx={{ flex: 1 }}
        >
          {RANGES.map((r) => <MenuItem key={r.value} value={r.value}>{r.label}</MenuItem>)}
        </TextField>
      </Stack>

      <Paper variant="outlined">
        <TableContainer sx={{ maxWidth: "100%", overflowX: "auto" }}>
          <Table size="small" aria-busy={loading}>
            <TableHead>
              <TableRow>
                {COLUMNS.map((c) => (
                  <TableCell key={c.label} align={c.align}
                    sortDirection={c.key && query.sort === c.key ? query.order : false}>
                    {c.key ? (
                      <TableSortLabel active={query.sort === c.key} direction={query.sort === c.key ? query.order : "asc"}
                        onClick={() => toggleSort(c.key!)}>
                        {c.label}
                      </TableSortLabel>
                    ) : c.label}
                  </TableCell>
                ))}
              </TableRow>
            </TableHead>
            <TableBody>
              {data?.items.length === 0 && (
                <TableRow><TableCell colSpan={COLUMNS.length}>
                  <Typography color="text.secondary" sx={{ py: 2 }}>No IPs match these filters.</Typography>
                </TableCell></TableRow>
              )}
              {data?.items.map((row) => {
                const busy = pending.has(row.ip);
                return (
                  <TableRow key={row.ip} hover>
                    <TableCell>
                      <Button size="small" onClick={() => setEventsIp(row.ip)} sx={{ textTransform: "none", fontFamily: "monospace" }}>
                        {row.ip}
                      </Button>
                    </TableCell>
                    <TableCell align="right">{row.hits}</TableCell>
                    <TableCell>{fmtTime(row.first_seen)}</TableCell>
                    <TableCell>{fmtTime(row.last_seen)}</TableCell>
                    <TableCell align="right">{row.c4xx || ""}</TableCell>
                    <TableCell align="right" sx={{ color: row.c5xx ? "error.main" : undefined }}>{row.c5xx || ""}</TableCell>
                    <TableCell>
                      <Box title={row.hosts.join(", ")}
                        sx={{ maxWidth: 200, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                        {row.hosts.join(", ")}
                      </Box>
                    </TableCell>
                    <TableCell align="right">
                      <Tooltip title={row.blocked
                        ? "Blocked. Click to unblock."
                        : "Adds this IP to the Caddy blocklist after Caddy reloads"}>
                        <span>
                          <Button size="small" color="error" disabled={busy}
                            variant={row.blocked ? "contained" : "outlined"}
                            aria-pressed={row.blocked}
                            sx={{ minWidth: 88 }}
                            onClick={() => {
                              if (row.blocked) setUnblockRow(row);
                              else { setNote(""); setConfirmIp(row); }
                            }}>
                            {row.blocked ? "Blocked" : "Block"}
                          </Button>
                        </span>
                      </Tooltip>
                    </TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        </TableContainer>
        <TablePagination
          component="div"
          count={data?.total ?? 0}
          page={Math.min(query.page, totalPages) - 1}
          rowsPerPage={query.page_size}
          rowsPerPageOptions={[10, 25, 50, 100]}
          onPageChange={(_, p) => setQuery((q) => ({ ...q, page: p + 1 }))}
          onRowsPerPageChange={(e) => setQuery((q) => ({ ...q, page_size: Number(e.target.value), page: 1 }))}
        />
      </Paper>

      <Dialog open={confirmIp !== null} onClose={() => setConfirmIp(null)} fullWidth maxWidth="xs">
        <DialogTitle>Block {confirmIp?.ip}?</DialogTitle>
        <DialogContent>
          <DialogContentText sx={{ mb: 2 }}>
            Want to block this IP? Caddy will refuse connections from this address after the
            blocklist reloads. Requests already in progress may still finish.
          </DialogContentText>
          <TextField autoFocus fullWidth size="small" label="Note (optional)" value={note}
            onChange={(e) => setNote(e.target.value)} inputProps={{ maxLength: 200 }} />
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setConfirmIp(null)}>Cancel</Button>
          <Button color="error" variant="contained" onClick={() => {
            const row = confirmIp!;
            setConfirmIp(null);
            void doBlock(row, note);
          }}>OK</Button>
        </DialogActions>
      </Dialog>

      <Dialog open={unblockRow !== null} onClose={() => setUnblockRow(null)} fullWidth maxWidth="xs">
        <DialogTitle>Unblock {unblockRow?.ip}?</DialogTitle>
        <DialogContent>
          <DialogContentText>
            Want to unblock this IP? Caddy will accept connections from it again after the
            blocklist reloads.
            {unblockRow?.blocked_by && unblockRow.blocked_by !== unblockRow.ip
              && ` It is covered by the range ${unblockRow.blocked_by}, and unblocking removes the whole range.`}
          </DialogContentText>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setUnblockRow(null)}>Cancel</Button>
          <Button color="error" variant="contained" onClick={() => {
            const row = unblockRow!;
            setUnblockRow(null);
            void doUnblock(row);
          }}>OK</Button>
        </DialogActions>
      </Dialog>

      <EventsDialog ip={eventsIp} range={query.range} onClose={() => setEventsIp(null)} />
    </Stack>
  );
}
