import type { Metadata } from "next";
import "./globals.css";
import PWARegister from "@/components/PWARegister";

export const metadata: Metadata = {
  title: "ATLAS | Trading Intelligence",
  description: "Stock and crypto market intelligence terminal",
  applicationName: "ATLAS Trading Intelligence",
  appleWebApp: { capable: true, statusBarStyle: "black-translucent", title: "ATLAS" },
  icons: { icon: "/icon.svg", apple: "/icon.svg" },
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return <html lang="en"><body><PWARegister />{children}</body></html>;
}
