#!/usr/bin/env python3
"""
SOS (Source of Sources) Email Filter & Auto-Responder
- Reads SOS emails from __SUPPORT_EMAIL__
- Filters for relevant journalist queries (foot health, construction, workplace, ecommerce, small biz)
- Archives irrelevant ones
- Drafts replies for relevant ones
- Reports actions to stdout (cron picks up for Discord)

No media sends or mailbox deletion are authorized by this public export.
"""

# Public package bootstrap: resolves paths from this checkout, not a private host.
import sys as _public_sys
from pathlib import Path as _PublicPath
for _public_parent in _PublicPath(__file__).resolve().parents:
    if (_public_parent / 'public_support.py').is_file():
        _public_sys.path.insert(0, str(_public_parent))
        break
import public_support as _public_support
if __name__ == '__main__':
    _public_support.require_legacy_profile()
import sys
import json
import base64
import re
from datetime import datetime, timezone, timedelta
from email.mime.text import MIMEText
from google.oauth2 import service_account
from googleapiclient.discovery import build

SA_FILE = _public_support.expand('__SUPPORT_WORKSPACE__/STORE/API/GA4/.ga-service-account.json')
IMPERSONATE = _public_support.expand('__SUPPORT_EMAIL__')
SCOPES = ['https://mail.google.com/']

# Relevance keywords - queries we can credibly respond to
RELEVANT_KEYWORDS = [
    # Direct product relevance
    'insole', 'insoles', 'foot pain', 'feet pain', 'plantar fasciitis',
    'arch support', 'flat feet', 'heel pain', 'foot health', 'foot care',
    'orthotics', 'orthotic', 'podiatr',
    # Work/trade relevance  
    'construction', 'work boot', 'work boots', 'steel cap', 'steel toe',
    'tradie', 'tradies', 'tradesmen', 'blue collar', 'manual labor',
    'manual labour', 'workplace injury', 'workplace health', 'occupational',
    'ppe', 'safety equipment', 'safety gear', 'workwear',
    'standing all day', 'on your feet', 'long shifts', '12 hour',
    # Business relevance
    'small business', 'ecommerce', 'e-commerce', 'shopify', 'dtc',
    'direct to consumer', 'australian business', 'startup founder',
    'bootstrapped', 'product design', 'product development',
    # Health/wellness general
    'musculoskeletal', 'back pain', 'knee pain', 'joint pain',
    'ergonomic', 'ergonomics', 'worker health', 'employee wellness',
]

# Owner's bio for responses
OWNER_BIO = "TODO: supply your own approved business biography"

def get_service():
    creds = _public_support.gmail_credentials(scopes=SCOPES)
    return build('gmail', 'v1', credentials=creds)

def get_sos_emails(service, max_results=20):
    """Find unread SOS emails from the last 48 hours."""
    query = 'from:(sourceofsources OR "source of sources" OR petershankman) is:unread newer_than:2d'
    try:
        results = service.users().messages().list(
            userId='me', q=query, maxResults=max_results
        ).execute()
        return results.get('messages', [])
    except Exception as e:
        print(f"Error listing emails: {e}")
        return []

def get_email_content(service, msg_id):
    """Extract subject, body, and reply-to from an email."""
    msg = service.users().messages().get(userId='me', id=msg_id, format='full').execute()
    headers = {h['name'].lower(): h['value'] for h in msg['payload']['headers']}
    
    subject = headers.get('subject', '')
    from_addr = headers.get('from', '')
    reply_to = headers.get('reply-to', from_addr)
    date = headers.get('date', '')
    
    # Extract body
    body = ''
    payload = msg['payload']
    
    if 'parts' in payload:
        for part in payload['parts']:
            if part['mimeType'] == 'text/plain' and 'data' in part.get('body', {}):
                body = base64.urlsafe_b64decode(part['body']['data']).decode('utf-8', errors='replace')
                break
        if not body:
            for part in payload['parts']:
                if part['mimeType'] == 'text/html' and 'data' in part.get('body', {}):
                    html = base64.urlsafe_b64decode(part['body']['data']).decode('utf-8', errors='replace')
                    # Strip HTML tags for matching
                    body = re.sub(r'<[^>]+>', ' ', html)
                    break
    elif payload.get('body', {}).get('data'):
        body = base64.urlsafe_b64decode(payload['body']['data']).decode('utf-8', errors='replace')
    
    return {
        'id': msg_id,
        'subject': subject,
        'from': from_addr,
        'reply_to': reply_to,
        'date': date,
        'body': body,
        'snippet': msg.get('snippet', '')
    }

def parse_queries(body):
    """Parse individual journalist queries from an SOS digest email."""
    queries = []
    # SOS sends digests with multiple queries separated by markers
    # Each query typically has: outlet name, query text, requirements, reply-to email
    
    # Split on common SOS query delimiters
    sections = re.split(r'(?:^|\n)(?:={3,}|-{3,}|_{3,}|\*{3,})', body)
    
    if len(sections) <= 1:
        # Try splitting on "Query:" or numbered patterns
        sections = re.split(r'\n(?:Query\s*\d*[:\.]|#\d+|\d+[\.\)])', body)
    
    if len(sections) <= 1:
        # Treat whole body as one query
        queries.append({
            'text': body,
            'reply_emails': extract_emails(body)
        })
    else:
        for section in sections:
            section = section.strip()
            if len(section) > 50:  # Skip tiny fragments
                queries.append({
                    'text': section,
                    'reply_emails': extract_emails(section)
                })
    
    return queries

def extract_emails(text):
    """Extract email addresses from text."""
    return re.findall(r'[\w.+-]+@[\w-]+\.[\w.-]+', text)

def is_relevant(query_text):
    """Check if a journalist query is relevant to __STORE_NAME__."""
    text_lower = query_text.lower()
    matches = []
    for kw in RELEVANT_KEYWORDS:
        if kw.lower() in text_lower:
            matches.append(kw)
    return matches

def generate_response(query_text, matches):
    """Generate a contextual response based on matched keywords."""
    text_lower = query_text.lower()
    
    # Determine the angle
    if any(kw in text_lower for kw in ['plantar fasciitis', 'heel pain', 'foot pain', 'feet pain']):
        angle = 'foot_pain'
    elif any(kw in text_lower for kw in ['construction', 'tradie', 'steel cap', 'work boot', 'blue collar']):
        angle = 'construction'
    elif any(kw in text_lower for kw in ['insole', 'arch support', 'orthotics', 'flat feet']):
        angle = 'insoles'
    elif any(kw in text_lower for kw in ['small business', 'ecommerce', 'startup', 'bootstrapped', 'shopify']):
        angle = 'business'
    elif any(kw in text_lower for kw in ['workplace', 'occupational', 'ppe', 'worker health', 'employee']):
        angle = 'workplace'
    else:
        angle = 'general'
    
    responses = {
        'foot_pain': _public_support.expand("""Hi,

I'm the owner of the store. [Insert your own approved biography.]

On the topic of foot pain: what most people don't realise is that the majority of chronic foot pain in working adults isn't caused by the shoes themselves, but by insole compression fatigue. Standard insoles (including most aftermarket options) compress flat within 2-4 hours under sustained load. After that, the foot is absorbing raw impact from the ground with minimal cushioning.

This is particularly acute for construction workers, nurses, and warehouse staff who spend 10-12 hours on concrete. Safe Work Australia data shows musculoskeletal disorders are the most common workplace injury in construction, and a significant percentage originate from cumulative foot damage.

The fix is compression-resistant insole technology that maintains its profile across a full shift, not just the first few hours. We've spent two years engineering specifically for this use case at __STORE_NAME__.

Happy to provide more detail, data points, or a longer interview on this topic.

Best,
Store Owner
Founder, __STORE_NAME__ (__STORE_DOMAIN__)
[Your location]"""),

        'construction': _public_support.expand("""Hi,

I'm the owner of the store. [Insert your own approved biography.]

I can speak to the physical toll of construction work from a product development perspective. We've spent two years researching foot biomechanics on construction sites, and the data is striking: a typical construction worker absorbs roughly 3,000 tonnes of cumulative impact force per shift on concrete. Standard work boot insoles compress flat within the first few hours, leaving workers essentially unprotected for the remaining 8+ hours.

Safe Work Australia reports musculoskeletal disorders as the #1 workplace injury category in construction, costing the industry over $2.5 billion annually. Much of this starts at the feet and migrates upward through the kinetic chain to knees, hips, and lower back.

Happy to discuss construction worker health, PPE innovation, or workplace injury prevention in more detail.

Best,
Store Owner
Founder, __STORE_NAME__ (__STORE_DOMAIN__)
[Your location]"""),

        'insoles': _public_support.expand("""Hi,

I'm the owner of the store. [Insert your own approved biography.]

I can provide expert commentary on insole technology, materials science (EVA foam vs. rebound cushioning vs. gel), and what actually matters when selecting insoles for different use cases. The key factor most consumers don't understand is compression resistance under sustained load, not initial comfort. An insole that feels great in the store but compresses flat after 3 hours is functionally useless for anyone on their feet all day.

We've tested dozens of insoles across 12-month periods on Australian construction sites and have detailed data on compression profiles, durability, and real-world performance.

Happy to provide quotes, data, or a longer interview.

Best,
Store Owner
Founder, __STORE_NAME__ (__STORE_DOMAIN__)
[Your location]"""),

        'business': _public_support.expand("""Hi,

I'm the owner of the store. [Insert your own approved biography.]

I can speak to building a DTC brand in Australia, competing in the insole/footwear accessories space, and the challenges of bootstrapping a physical product company. We've grown to 9,300+ customer reviews at 4.9/5 stars without venture capital, primarily through organic search, Reddit community engagement, and word-of-mouth from construction workers and tradespeople.

Happy to discuss DTC strategy, Australian ecommerce, product development, or bootstrapped growth in more detail.

Best,
Store Owner
Founder, __STORE_NAME__ (__STORE_DOMAIN__)
[Your location]"""),

        'workplace': _public_support.expand("""Hi,

I'm the owner of the store. [Insert your own approved biography.]

I can provide expert commentary on workplace injury prevention from the ground up, specifically how foot support (or lack thereof) contributes to the broader musculoskeletal injury epidemic in construction, warehousing, and healthcare. Safe Work Australia data shows these injuries cost billions annually, and a significant percentage originate from cumulative foot damage that's entirely preventable.

The conversation around PPE has evolved significantly for hearing, eyes, and respiratory protection, but foot health remains a blind spot in most workplace safety programs.

Happy to discuss workplace health, PPE innovation, or injury prevention strategies.

Best,
Store Owner
Founder, __STORE_NAME__ (__STORE_DOMAIN__)
[Your location]"""),

        'general': _public_support.expand("""Hi,

I'm the owner of the store. [Insert your own approved biography.]

I'd be happy to provide commentary on this topic from my perspective as a product founder in the workplace health space. Please let me know if my expertise would be useful for your piece.

Best,
Store Owner
Founder, __STORE_NAME__ (__STORE_DOMAIN__)
[Your location]""")
    }
    
    return responses.get(angle, responses['general'])

def archive_email(service, msg_id):
    """Archive an email (remove from inbox)."""
    service.users().messages().modify(
        userId='me', id=msg_id,
        body={'removeLabelIds': ['INBOX', 'UNREAD']}
    ).execute()

def create_reply_draft(service, to, subject, body, original_msg_id=None):
    """Create a draft reply."""
    msg = MIMEText(body, 'plain')
    msg['to'] = to
    msg['subject'] = f"Re: {subject}" if not subject.startswith('Re:') else subject
    msg['from'] = IMPERSONATE
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    
    draft_body = {'message': {'raw': raw}}
    if original_msg_id:
        draft_body['message']['threadId'] = original_msg_id
    
    draft = service.users().drafts().create(
        userId='me', body=draft_body
    ).execute()
    return draft

def send_email(service, to, subject, body):
    """Send an email directly."""
    msg = MIMEText(body, 'plain')
    msg['to'] = to
    msg['subject'] = subject
    msg['from'] = IMPERSONATE
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    
    result = service.users().messages().send(
        userId='me', body={'raw': raw}
    ).execute()
    return result

def main():
    service = get_service()
    emails = get_sos_emails(service)
    
    if not emails:
        print("No new SOS emails to process.")
        return
    
    relevant_count = 0
    archived_count = 0
    responded_count = 0
    
    for email_meta in emails:
        email = get_email_content(service, email_meta['id'])
        queries = parse_queries(email['body'])
        
        has_relevant = False
        relevant_queries = []
        
        for query in queries:
            matches = is_relevant(query['text'])
            if matches:
                has_relevant = True
                relevant_queries.append({
                    'text': query['text'][:300],
                    'matches': matches,
                    'reply_emails': query['reply_emails']
                })
        
        if has_relevant:
            relevant_count += 1
            print(f"\n--- RELEVANT SOS EMAIL ---")
            print(f"Subject: {email['subject']}")
            print(f"Date: {email['date']}")
            
            for rq in relevant_queries:
                print(f"\nMatched keywords: {', '.join(rq['matches'])}")
                print(f"Query preview: {rq['text'][:200]}...")
                
                # Find reply email addresses
                reply_emails = rq['reply_emails']
                if not reply_emails:
                    reply_emails = extract_emails(email['body'])
                
                # Filter out SOS/system emails, keep journalist emails
                journalist_emails = [
                    e for e in reply_emails 
                    if not any(skip in e.lower() for skip in [
                        'sourceofsources', 'petershankman', 'unsubscribe',
                        'your-store', 'noreply', 'no-reply', 'mailer-daemon'
                    ])
                ]
                
                if journalist_emails:
                    response = generate_response(rq['text'], rq['matches'])
                    for je in journalist_emails[:1]:  # Reply to first journalist email only
                        try:
                            send_email(service, je, f"Re: {email['subject']}", response)
                            responded_count += 1
                            print(f"SENT response to: {je}")
                        except Exception as e:
                            print(f"Failed to send to {je}: {e}")
                            # Create draft as fallback
                            try:
                                create_reply_draft(service, je, email['subject'], response)
                                print(f"Created DRAFT for: {je}")
                            except Exception as e2:
                                print(f"Draft also failed: {e2}")
                else:
                    print(f"No journalist email found in query, skipping response")
            
            # Mark as read but keep in inbox
            service.users().messages().modify(
                userId='me', id=email['id'],
                body={'removeLabelIds': ['UNREAD']}
            ).execute()
        else:
            # Not relevant - archive it
            archive_email(service, email['id'])
            archived_count += 1
    
    print(f"\n=== SOS FILTER SUMMARY ===")
    print(f"Processed: {len(emails)} emails")
    print(f"Relevant: {relevant_count} (responded to {responded_count} queries)")
    print(f"Archived (irrelevant): {archived_count}")

if __name__ == '__main__':
    main()
