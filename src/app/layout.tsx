import type { Metadata } from "next";
import type { ReactNode } from "react";
import { Inter, JetBrains_Mono } from "next/font/google";
import "./globals.css";
import { ToastProvider } from "@/components/ToastProvider";
import { DialogProvider } from "@/components/DialogProvider";

// Interface type and code type, loaded once and exposed as CSS variables the
// token layer in globals.css reads.
const inter = Inter({
  subsets: ["latin"],
  variable: "--font-inter",
  display: "swap",
});

const jetbrains = JetBrains_Mono({
  subsets: ["latin"],
  variable: "--font-jetbrains",
  display: "swap",
});

export const metadata: Metadata = {
  title: "RITZZ — Personal Engineering Intelligence Lab",
  description:
    "A collaborative engineering lab: a browser IDE with RITZZ, an agentic AI assistant that reads, plans, edits and verifies the whole project beside you.",
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html
      lang="en"
      className={`h-full antialiased ${inter.variable} ${jetbrains.variable}`}
    >
      <body className="min-h-full flex flex-col bg-(--surface-panel)">
        <ToastProvider>
          <DialogProvider>{children}</DialogProvider>
        </ToastProvider>
      </body>
    </html>
  );
}
