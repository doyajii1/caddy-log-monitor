import { createTheme, type PaletteMode } from "@mui/material/styles";

// Follows the OS light/dark setting. Brand colours are placeholders: change here only.
export function makeTheme(mode: PaletteMode) {
  return createTheme({
    palette: {
      mode,
      primary: { main: mode === "dark" ? "#90caf9" : "#1565c0" },
      secondary: { main: mode === "dark" ? "#ce93d8" : "#6a1b9a" },
      error: { main: mode === "dark" ? "#ef9a9a" : "#c62828" },
      warning: { main: mode === "dark" ? "#ffcc80" : "#ef6c00" },
      success: { main: mode === "dark" ? "#a5d6a7" : "#2e7d32" },
    },
    shape: { borderRadius: 10 },
    typography: {
      fontFamily: '"Inter", "Roboto", "Helvetica", "Arial", sans-serif',
    },
    components: {
      MuiTableCell: {
        styleOverrides: {
          root: { whiteSpace: "nowrap" },
        },
      },
    },
  });
}

export function preferredMode(): PaletteMode {
  try {
    return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  } catch {
    return "light";
  }
}
