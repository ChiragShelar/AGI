import "./globals.css";
import type { ReactNode } from "react";

export const metadata = {
  title: "Amber Computer: Project Alpha",
  description: "An autonomous project engineer for construction",
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
