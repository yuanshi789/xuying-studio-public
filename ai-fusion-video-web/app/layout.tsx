import type { Metadata } from "next";
import Script from "next/script";
import "./fonts/noto-sans-sc/font.css";
import "./globals.css";
import { ThemeProvider } from "@/components/theme-provider";
import { Toaster } from "@/components/ui/sonner";
import { ConfirmProvider } from "@/components/ui/confirm-dialog";
import { TooltipProvider } from "@/components/ui/tooltip";
import { GlobalClientErrorNotifier } from "@/components/global-client-error-notifier";
import { ApplicationErrorBoundary } from "@/components/application-error-boundary";
import { BRAND_APP_ICON_SRC, BRAND_FAVICON_SRC, BRAND_NAME } from "@/lib/brand";

const uiFontFamily =
  '"Noto Sans SC Variable", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", "Noto Sans CJK SC", sans-serif';

export const metadata: Metadata = {
  title: {
    template: `%s - ${BRAND_NAME}`,
    default: BRAND_NAME,
  },
  applicationName: BRAND_NAME,
  description: "视频大纲提取、剧集改写与工作簿导出",
  icons: {
    icon: [
      { url: BRAND_FAVICON_SRC, type: "image/x-icon", sizes: "16x16 32x32 48x48" },
      { url: BRAND_APP_ICON_SRC, type: "image/png", sizes: "192x192" },
    ],
    shortcut: [{ url: BRAND_FAVICON_SRC, type: "image/x-icon" }],
    apple: [{ url: "/apple-icon.png", type: "image/png", sizes: "180x180" }],
  },
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html
      lang="zh-CN"
      style={{ fontFamily: uiFontFamily }}
      suppressHydrationWarning
    >
      <head>
        <Script src="/runtime-config.js" strategy="beforeInteractive" />
      </head>
      <body className="antialiased">
        <ThemeProvider
          attribute="class"
          defaultTheme="light"
          storageKey="xuying-theme"
          enableSystem={false}
        >
          <TooltipProvider>
            <GlobalClientErrorNotifier />
            <Toaster richColors position="top-center" />
            <ConfirmProvider>
              <ApplicationErrorBoundary>
                {children}
              </ApplicationErrorBoundary>
            </ConfirmProvider>
          </TooltipProvider>
        </ThemeProvider>
      </body>
    </html>
  );
}
