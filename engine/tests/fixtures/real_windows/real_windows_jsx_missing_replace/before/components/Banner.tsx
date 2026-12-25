import Link from "next/link";

import { content } from "@/src/content";

export function Banner() {
  return (
    <section className="banner">
      <div className="banner-inner">
        <div className="banner-text">
          <h1>{content.banner.title}</h1>
          <div className="banner-actions">
            <Link
              href={content.banner.mainAction.href}
              className="btn btn-main rounded-[6px] focus-visible:outline-none focus-visible:ring-[3px]"
            >
              {content.banner.mainAction.label}
              <svg aria-hidden="true" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="2" className="size-3 shrink-0 motion-safe:transition-transform">
                <path d="M2 8h12m-4-4 4 4-4 4" />
              </svg>
            </Link>

            <Link
              href={content.banner.sideAction.href}
              className="btn btn-side"
            >
              {content.banner.sideAction.label}
            </Link>
          </div>
        </div>
      </div>
    </section>
  );
}
