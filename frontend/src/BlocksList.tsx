import { useCallback, useEffect, useState } from "react";
import {
  Button, Paper, Stack, Table, TableBody, TableCell, TableContainer, TableHead, TableRow, Typography,
} from "@mui/material";
import { api, type BlockRow } from "./api";
import { fmtTime } from "./format";

interface Props {
  refreshKey: number;
  onChanged: () => void;
  onError: (message: string) => void;
  onNotice: (message: string) => void;
}

export default function BlocksList({ refreshKey, onChanged, onError, onNotice }: Props) {
  const [items, setItems] = useState<BlockRow[] | null>(null);
  const [pending, setPending] = useState<Set<string>>(new Set());

  const load = useCallback(() => {
    api.blocks().then((d) => setItems(d.items)).catch((e: Error) => onError(e.message));
  }, [onError]);

  useEffect(() => { load(); }, [load, refreshKey]);

  async function unblock(ip: string) {
    setPending((p) => new Set(p).add(ip));
    try {
      await api.unblock(ip);
      onNotice(`Unblocked ${ip}`);
      onChanged();
    } catch (e) {
      onError(e instanceof Error ? e.message : "Unblock failed");
    } finally {
      setPending((p) => {
        const n = new Set(p);
        n.delete(ip);
        return n;
      });
    }
  }

  return (
    <Stack spacing={2}>
      <Typography variant="body2" color="text.secondary">
        Addresses in this list are blocked in Caddy. An entry is added here only after Caddy reloads successfully.
      </Typography>
      <Paper variant="outlined">
        <TableContainer sx={{ overflowX: "auto" }}>
          <Table size="small">
            <TableHead>
              <TableRow>
                <TableCell>IP or range</TableCell>
                <TableCell>Note</TableCell>
                <TableCell>Blocked on</TableCell>
                <TableCell align="right" />
              </TableRow>
            </TableHead>
            <TableBody>
              {items?.length === 0 && (
                <TableRow><TableCell colSpan={4}>
                  <Typography color="text.secondary" sx={{ py: 2 }}>Nothing is blocked.</Typography>
                </TableCell></TableRow>
              )}
              {items?.map((b) => (
                <TableRow key={b.ip} hover>
                  <TableCell sx={{ fontFamily: "monospace" }}>{b.ip}</TableCell>
                  <TableCell sx={{ whiteSpace: "normal", maxWidth: 420, wordBreak: "break-word" }}>{b.note || "—"}</TableCell>
                  <TableCell>{fmtTime(b.created_at)}</TableCell>
                  <TableCell align="right">
                    <Button size="small" variant="outlined" disabled={pending.has(b.ip)} onClick={() => unblock(b.ip)}>
                      Unblock
                    </Button>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </TableContainer>
      </Paper>
    </Stack>
  );
}
