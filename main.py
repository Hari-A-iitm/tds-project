from fastapi import FastAPI, HTTPException, BackgroundTasks
from pydantic import BaseModel
import os
from dotenv import load_dotenv
from github import Github
from groq import Groq
import requests
import time
import base64
from typing import List, Dict, Optional

load_dotenv()

app = FastAPI()

# Load environment variables
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN")
GROQ_API_KEY = os.getenv("GROQ_API_KEY")
MY_SECRET = os.getenv("MY_SECRET")
GITHUB_USERNAME = os.getenv("GITHUB_USERNAME")

# Initialize clients
groq_client = Groq(api_key=GROQ_API_KEY)
g = Github(GITHUB_TOKEN)

# Request model
class ProjectRequest(BaseModel):
    email: str
    secret: str
    task: str
    round: int
    nonce: str
    brief: str
    checks: List[str]
    evaluation_url: str
    attachments: Optional[List[Dict]] = []

# Generate code with LLM
def generate_code_with_llm(brief: str, checks: List[str], attachments: List[Dict]) -> Dict[str, str]:
    """Uses Groq to generate HTML code based on the brief"""
    
    attachment_info = "\n".join([f"- {att['name']}: Available as data URI" for att in attachments])
    checks_info = "\n".join([f"- {check}" for check in checks])
    
    prompt = f"""You are an expert web developer. Create a complete, working single-page HTML application.

REQUIREMENTS:
{brief}

EVALUATION CRITERIA (code will be tested with these):
{checks_info}

ATTACHMENTS AVAILABLE:
{attachment_info}

IMPORTANT RULES:
1. Generate a SINGLE HTML file with inline CSS and JavaScript
2. Use exact element IDs mentioned in requirements
3. Load all external libraries from CDN (jsdelivr, cdnjs)
4. Make it fully functional - no placeholders
5. Handle all edge cases
6. Use Bootstrap 5 if mentioned
7. Ensure all JavaScript checks will pass

Generate ONLY the HTML code, nothing else. Start with <!DOCTYPE html>"""

    chat_completion = groq_client.chat.completions.create(
        messages=[
            {"role": "system", "content": "You are an expert web developer who writes clean, working code."},
            {"role": "user", "content": prompt}
        ],
        model="llama-3.3-70b-versatile",
        temperature=0.3
    )
    
    html_code = chat_completion.choices[0].message.content.strip()
    
    # Remove markdown code blocks if present
    backticks = "```"
    if backticks + "html" in html_code:
        html_code = html_code.split(backticks + "html")[1].split(backticks)[0].strip()
    elif backticks in html_code:
        parts = html_code.split(backticks)
        if len(parts) >= 3:
            html_code = parts[1].strip()
    
    # Generate README
    readme_prompt = f"""Create a professional README.md for this project:

Project Brief: {brief}

Include these sections:
1. # Project Title
2. ## Summary (2-3 sentences)
3. ## Setup (just open index.html)
4. ## Usage (how to use the app)
5. ## Code Explanation (brief technical overview)
6. ## License (MIT License)

Keep it professional and concise."""

    readme_response = groq_client.chat.completions.create(
        messages=[{"role": "user", "content": readme_prompt}],
        model="llama-3.3-70b-versatile",
        temperature=0.5
    )
    
    readme_content = readme_response.choices[0].message.content.strip()
    
    return {"html": html_code, "readme": readme_content}

# Create GitHub repository
def create_github_repo(task_name: str, html_code: str, readme: str, attachments: List[Dict]) -> Dict[str, str]:
    """Creates a new GitHub repo and enables Pages"""
    
    user = g.get_user()
    repo_name = f"tds-{task_name}"
    
    # Create repository
    repo = user.create_repo(
        name=repo_name,
        description=f"TDS Project - {task_name}",
        private=False,
        auto_init=False
    )
    
    # MIT License
    mit_license = """MIT License

Copyright (c) 2025

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE."""
    
    # Create files
    repo.create_file("LICENSE", "Add MIT License", mit_license, branch="main")
    repo.create_file("README.md", "Add README", readme, branch="main")
    repo.create_file("index.html", "Add main application", html_code, branch="main")
    
    # Save attachments
    for att in attachments:
        if 'url' in att and att['url'].startswith('data:'):
            try:
                data_part = att['url'].split(',')[1]
                file_content = base64.b64decode(data_part)
                repo.create_file(att['name'], f"Add attachment {att['name']}", file_content, branch="main")
            except:
                pass
    
    # Enable GitHub Pages
    try:
        repo.create_pages_site(source={"branch": "main", "path": "/"})
    except:
        pass
    
    # Get commit SHA
    commits = repo.get_commits()
    commit_sha = list(commits)[0].sha
    
    pages_url = f"https://{GITHUB_USERNAME}.github.io/{repo_name}/"
    
    return {
        "repo_url": repo.html_url,
        "commit_sha": commit_sha,
        "pages_url": pages_url
    }

# Send evaluation callback
def send_evaluation(eval_url: str, payload: Dict, max_retries: int = 5):
    """Notifies evaluation server with exponential backoff"""
    
    delay = 1
    for attempt in range(max_retries):
        try:
            response = requests.post(eval_url, json=payload, headers={"Content-Type": "application/json"}, timeout=30)
            
            if response.status_code == 200:
                print(f"✓ Evaluation callback successful")
                return True
            else:
                print(f"✗ Evaluation returned {response.status_code}, retrying in {delay}s...")
                
        except Exception as e:
            print(f"✗ Evaluation failed: {e}, retrying in {delay}s...")
        
        time.sleep(delay)
        delay *= 2
    
    print(f"✗ Evaluation failed after {max_retries} attempts")
    return False

# Main processing function
def process_request(request: ProjectRequest):
    """Orchestrates everything - generates code, creates repo, deploys, notifies"""
    
    print(f"\n{'='*50}")
    print(f"Processing Round {request.round} for task: {request.task}")
    print(f"{'='*50}\n")
    
    try:
        # Generate code
        print("1. Generating code with Groq LLM...")
        code_result = generate_code_with_llm(request.brief, request.checks, request.attachments)
        print("   ✓ Code generated")
        
        # Create/update repo
        if request.round == 1:
            print("2. Creating GitHub repository...")
            repo_info = create_github_repo(request.task, code_result["html"], code_result["readme"], request.attachments)
            print(f"   ✓ Repository created: {repo_info['repo_url']}")
        else:
            print("2. Updating existing repository...")
            repo_name = f"tds-{request.task}"
            repo = g.get_user().get_repo(repo_name)
            
            # Update files
            index_file = repo.get_contents("index.html")
            repo.update_file("index.html", f"Update for round {request.round}", code_result["html"], index_file.sha)
            
            readme_file = repo.get_contents("README.md")
            repo.update_file("README.md", f"Update README for round {request.round}", code_result["readme"], readme_file.sha)
            
            commits = repo.get_commits()
            repo_info = {
                "repo_url": repo.html_url,
                "commit_sha": list(commits)[0].sha,
                "pages_url": f"https://{GITHUB_USERNAME}.github.io/{repo_name}/"
            }
            print(f"   ✓ Repository updated")
        
        # Wait for Pages to deploy
        print("3. Waiting for GitHub Pages to deploy (2 minutes)...")
        time.sleep(120)
        
        # Send evaluation callback
        print("4. Sending evaluation callback...")
        eval_payload = {
            "email": request.email,
            "task": request.task,
            "round": request.round,
            "nonce": request.nonce,
            "repo_url": repo_info["repo_url"],
            "commit_sha": repo_info["commit_sha"],
            "pages_url": repo_info["pages_url"]
        }
        
        send_evaluation(request.evaluation_url, eval_payload)
        
        print(f"\n{'='*50}")
        print(f"✓ COMPLETED Round {request.round}")
        print(f"{'='*50}\n")
        
    except Exception as e:
        print(f"\n✗ ERROR: {e}\n")
        raise

# API endpoint
@app.post("/api/project")
async def handle_project_request(request: ProjectRequest, background_tasks: BackgroundTasks):
    """Main endpoint that instructors will POST to"""
    
    # Verify secret
    if request.secret != MY_SECRET:
        raise HTTPException(status_code=401, detail="Invalid secret")
    
    # Add processing to background
    background_tasks.add_task(process_request, request)
    
    # Return 200 immediately
    return {"status": "accepted", "message": "Request is being processed"}

@app.get("/")
async def root():
    return {"message": "TDS Project API is running", "status": "ready"}
