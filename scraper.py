import asyncio

from playwright.async_api import async_playwright
from bs4 import BeautifulSoup

import argparse
import sys

def format_content(content, fmt="html"):
    """
    Formats the HTML content based on the specified format.
    """
    if fmt == "html":
        return content
    
    soup = BeautifulSoup(content, "html.parser")
    
    if fmt == "plain":
        return soup.get_text(separator="\n", strip=True)
    
    if fmt == "markdown":
        # Replace links with [text](href)
        for a in soup.find_all("a", href=True):
            a.replace_with(f"[{a.get_text(strip=True)}]({a['href']})")
        return soup.get_text(separator="\n", strip=True)
    
    if fmt == "link":
        # Replace links with text (href)
        for a in soup.find_all("a", href=True):
            a.replace_with(f"{a.get_text(strip=True)} ({a['href']})")
        return soup.get_text(separator="\n", strip=True)
        
    return content

async def scrape_url(url, output_file=None, fmt="html", wait_ms=0, wait_until="networkidle"):
    """
    Scrapes the HTML content of a given URL using Playwright.
    """
    async with async_playwright() as p:
        try:
            browser = await p.chromium.launch(headless=True)
            page = await browser.new_page()
            
            print(f"Navigating to {url}...")
            # specific user agent to avoid being blocked by some sites
            await page.set_extra_http_headers({
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36"
            })
            
            await page.goto(url, wait_until=wait_until, timeout=60000)
            
            if wait_ms > 0:
                print(f"Waiting for {wait_ms}ms...")
                await page.wait_for_timeout(wait_ms)
            
            content = await page.content()
            content = format_content(content, fmt)
            
            if output_file:
                with open(output_file, "w", encoding="utf-8") as f:
                    f.write(content)
                print(f"Content saved to {output_file}")
            else:
                # Print first 500 chars to avoid flooding terminal if no output file
                print("\n--- Content Snippet (first 500 chars) ---")
                print(content[:500])
                print("...\n---------------------------------------")
                print(f"Total content length: {len(content)} characters")

            await browser.close()
            return content

        except Exception as e:
            print(f"Error scraping {url}: {e}", file=sys.stderr)
            return None

def main():
    parser = argparse.ArgumentParser(description="Universal Web Scraper using Playwright")
    parser.add_argument("url", help="The URL to scrape")
    parser.add_argument("--output", "-o", help="File path to save the content")
    parser.add_argument("--format", "-f", choices=["html", "plain", "markdown", "link"], default="html", help="Output format")
    parser.add_argument("--wait", "-w", type=int, default=0, help="Wait time in milliseconds after load")
    
    # Backward compatibility for --clean
    parser.add_argument("--clean", "-c", action="store_true", help="Deprecated: Use --format plain instead")
    
    parser.add_argument("--wait-until", choices=["load", "domcontentloaded", "networkidle", "commit"], default="networkidle", help="Wait until condition for page load")
    
    args = parser.parse_args()
    
    fmt = args.format
    if args.clean:
        fmt = "plain"
    
    asyncio.run(scrape_url(args.url, args.output, fmt, args.wait, args.wait_until))

if __name__ == "__main__":
    main()
