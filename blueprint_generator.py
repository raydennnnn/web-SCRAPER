import asyncio
import argparse
import sys
import json
import re
from playwright.async_api import async_playwright
from bs4 import BeautifulSoup

def is_dynamic_id(element_id):
    """
    Heuristic to detect dynamic IDs.
    Returns True if ID looks generated (e.g., contains long random numbers).
    """
    if not element_id:
        return False
    # Common patterns for dynamic IDs:
    if re.search(r'\d{5,}', element_id): # 5+ digits in a row
        return True
    if re.search(r'[a-f0-9]{8,}', element_id): # long hex string
        return True
    if re.search(r'ember\d+', element_id) or re.search(r'react-\d+', element_id):
        return True
    return False

def get_stable_selector(tag):
    """
    Generates the best possible selector for a BeautifulSoup tag.
    Returns (selector, risk_level).
    Used for the JSON blueprint mode.
    """
    # 1. Start with data attributes (High stability)
    for attr in ['data-testid', 'data-cy', 'data-test', 'data-automation-id']:
        if tag.has_attr(attr):
            return (f"[{attr}='{tag[attr]}']", "Low")
    
    # 2. Name attribute for inputs (High stability)
    if tag.name == 'input' and tag.has_attr('name'):
        return (f"input[name='{tag['name']}']", "Low")
    
    # 3. ID (analyze for stability)
    if tag.has_attr('id'):
        element_id = tag['id']
        if not is_dynamic_id(element_id):
            return (f"#{element_id}", "Low")
            
    # 4. Input types with stable attributes
    if tag.name == 'input' and tag.has_attr('type'):
        return (f"input[type='{tag['type']}']", "Medium")

    # 5. Class names (Medium risk)
    if tag.has_attr('class'):
        classes = tag.get('class')
        class_selector = "." + ".".join(classes)
        return (class_selector, "Medium")
        
    # 6. Fallback: Tag name (High risk)
    return (tag.name, "High")

def analyze_element(tag):
    """
    Analyzes a single element and returns its blueprint dict.
    """
    primary_selector, risk = get_stable_selector(tag)
    
    fallback_selector = ""
    if risk != "Low" and tag.has_attr('id'):
         fallback_selector = f"#{tag['id']} (Dynamic Risk)"
    elif tag.name == 'input' and tag.has_attr('type'):
         fallback_selector = f"input[type='{tag['type']}']"

    description = f"Element: {tag.name}"
    if tag.has_attr('placeholder'):
        description += f", Pattern: {tag['placeholder']}"
    if tag.text and len(tag.text) < 50:
        description += f", Text: {tag.text.strip()}"

    element_type = tag.name
    if tag.name == 'input' and tag.has_attr('type'):
        element_type = f"input[{tag['type']}]"

    interaction = ""
    # Helper to escape quotes for the selector string in the generated code
    safe_selector = primary_selector.replace("'", "\\'")
    
    if tag.name == 'button' or (tag.name == 'input' and tag.get('type') in ['submit', 'button']):
        interaction = f"await page.click('{safe_selector}')"
    elif tag.name == 'input' and tag.get('type') in ['text', 'password', 'email', 'search']:
        interaction = f"await page.fill('{safe_selector}', 'example_value')"
    elif tag.name == 'select':
        interaction = f"await page.select_option('{safe_selector}', 'option_value')"

    return {
        "description": description,
        "type": element_type,
        "primary_selector": primary_selector,
        "fallback_selector": fallback_selector,
        "risk_level": risk,
        "interaction_example_puppeteer": interaction
    }

def get_strict_selector(tag, soup):
    """
    Generates a STRICT, UNIQUE CSS selector for automation.
    Follows ID > Name > Data > Type > Class > Tag hierarchy.
    """
    selector = None
    
    # 1. ID
    if tag.has_attr('id') and not is_dynamic_id(tag['id']):
        candidate = f"#{tag['id']}"
        if len(soup.select(candidate)) == 1:
            return candidate

    # 2. Name (for inputs, selects, textareas)
    if tag.name in ['input', 'select', 'textarea'] and tag.has_attr('name'):
        candidate = f"{tag.name}[name='{tag['name']}']"
        # If multiple inputs have same name (e.g. radios), refine with value
        if len(soup.select(candidate)) > 1 and tag.has_attr('value'):
             candidate = f"{tag.name}[name='{tag['name']}'][value='{tag['value']}']"
        
        if len(soup.select(candidate)) == 1:
            return candidate

    # 3. Data attributes
    for attr in tag.attrs:
        if attr.startswith('data-'):
            candidate = f"[{attr}='{tag[attr]}']"
            if len(soup.select(candidate)) == 1:
                return candidate

    # 4. Type (Button/Input)
    if tag.has_attr('type'):
        candidate = f"{tag.name}[type='{tag['type']}']"
        if len(soup.select(candidate)) == 1:
            return candidate

    # 5. Class (Unique combinations)
    if tag.has_attr('class'):
        classes = tag.get('class')
        if classes:
            # Try full class combo
            candidate = "." + ".".join(classes)
            if len(soup.select(candidate)) == 1:
                return candidate
            # Try combining tag with class
            candidate = f"{tag.name}.{'.'.join(classes)}"
            if len(soup.select(candidate)) == 1:
                return candidate

    # 6. Fallback: Parent ID + Tag
    # Look for a parent with a stable ID
    parent = tag.find_parent(id=True)
    if parent and not is_dynamic_id(parent['id']):
        candidate = f"#{parent['id']} {tag.name}"
        if len(soup.select(candidate)) == 1:
            return candidate
        
        # Parent ID + Tag + Type
        if tag.has_attr('type'):
             candidate = f"#{parent['id']} {tag.name}[type='{tag['type']}']"
             if len(soup.select(candidate)) == 1:
                 return candidate

    # 7. Last Resort: Tag + Attribute pairs (e.g. href, placeholder)
    if tag.has_attr('href'):
        # Only if it looks like a path, not full dynamic URL
        href = tag['href']
        if not href.startswith('http') and len(href) < 50:
             candidate = f"{tag.name}[href='{href}']"
             if len(soup.select(candidate)) == 1:
                return candidate
    
    if tag.has_attr('placeholder'):
         candidate = f"{tag.name}[placeholder='{tag['placeholder']}']"
         if len(soup.select(candidate)) == 1:
            return candidate

    return None

async def generate_blueprint(url, output_file=None, simple_mode=False):
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page()
        
        try:
            # Handle local file paths
            if not url.startswith('http') and not url.startswith('file://'):
                 import os
                 url = f"file://{os.path.abspath(url)}"

            print(f"Navigating to {url}...", file=sys.stderr)
            await page.goto(url, wait_until="networkidle", timeout=60000)
            content = await page.content()
            soup = BeautifulSoup(content, 'html.parser')
            
            if simple_mode:
                # STRICT MODE: Plain selectors only
                selectors = set()
                target_tags = ['form', 'input', 'textarea', 'select', 'button', 'table', 'a']
                
                # Find all potential elements
                all_elements = soup.find_all(target_tags)
                
                for el in all_elements:
                    # Filter out irrelevant links/elements?
                    # Keep forms, inputs, buttons, tables. 
                    # For links, maybe only those with specific roles or classes? or all?
                    # User asked for "Links" in the list.
                    
                    sel = get_strict_selector(el, soup)
                    if sel:
                        selectors.add(sel)
                
                # Print sorted selectors
                for sel in sorted(selectors):
                    print(sel)
                    
            else:
                # DEFAULT MODE: JSON Blueprint
                blueprint = {
                    "forms": [],
                    "inputs": [],
                    "dropdowns": [],
                    "buttons": [],
                    "tables": [],
                    "links": [],
                    "pagination": [], 
                    "file_downloads": [],
                    "automation_strategy": {}
                }

                # --- Analyze Forms ---
                for form in soup.find_all('form'):
                    form_data = analyze_element(form)
                    form_data['method'] = form.get('method', 'get').upper()
                    form_data['action'] = form.get('action', '')
                    
                    inputs = []
                    for inp in form.find_all(['input', 'textarea', 'select']):
                         inputs.append(analyze_element(inp))
                    form_data['inputs'] = inputs
                    blueprint['forms'].append(form_data)

                # --- Analyze Standalone Inputs ---
                for inp in soup.find_all(['input', 'textarea']):
                    if inp.get('type') not in ['hidden', 'submit', 'button', 'image']:
                        blueprint['inputs'].append(analyze_element(inp))

                # --- Analyze Dropdowns ---
                for select in soup.find_all('select'):
                    blueprint['dropdowns'].append(analyze_element(select))
                
                # --- Analyze Buttons ---
                for btn in soup.find_all(['button']):
                    blueprint['buttons'].append(analyze_element(btn))
                for inp_btn in soup.find_all('input', type=['submit', 'button', 'reset']):
                    blueprint['buttons'].append(analyze_element(inp_btn))
                
                # --- Analyze Links ---
                for a in soup.find_all('a', href=True):
                    if 'btn' in a.get('class', []) or a.get('role') == 'button':
                         blueprint['buttons'].append(analyze_element(a))
                    else:
                         blueprint['links'].append(analyze_element(a))

                # --- Analyze Tables ---
                for table in soup.find_all('table'):
                    table_data = analyze_element(table)
                    headers = [th.get_text(strip=True) for th in table.find_all('th')]
                    table_data['headers'] = headers
                    table_data['rows_count'] = len(table.find_all('tr'))
                    blueprint['tables'].append(table_data)

                blueprint['automation_strategy'] = {
                    "recommended_flow": "Wait for networkidle. Interact with forms using stable selectors.",
                    "risk_analysis": "Check 'risk_level' fields. High risk selectors (indices/dynamic IDs) may break on site updates.",
                    "selector_stability_summary": f"Found {len(blueprint['forms'])} forms, {len(blueprint['inputs'])} inputs."
                }
                
                output_json = json.dumps(blueprint, indent=2)
                
                if output_file:
                    with open(output_file, 'w', encoding='utf-8') as f:
                        f.write(output_json)
                    print(f"Blueprint saved to {output_file}", file=sys.stderr)
                else:
                    print(output_json)

        except Exception as e:
            print(f"Error analyzing {url}: {e}", file=sys.stderr)
        
        finally:
            await browser.close()

def main():
    parser = argparse.ArgumentParser(description="Automation Blueprint Generator")
    parser.add_argument("url", help="The URL (or file path) to analyze")
    parser.add_argument("--output", "-o", help="File path to save the JSON blueprint")
    parser.add_argument("--simple", action="store_true", help="Output only stable CSS selectors (one per line)")
    
    args = parser.parse_args()
    asyncio.run(generate_blueprint(args.url, args.output, args.simple))

if __name__ == "__main__":
    main()
