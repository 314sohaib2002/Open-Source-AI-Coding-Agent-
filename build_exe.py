"""
Build Script for AI Coding Agent Assistant Executable
Run this script to create the standalone .exe file.

Usage:
    python build_exe.py
"""

import subprocess
import sys
import os
import shutil
from pathlib import Path

# Make emoji/Unicode prints safe on the Windows cp1252 console
try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass


def check_and_install_pyinstaller():
    """Check if PyInstaller is installed, install if not."""
    try:
        import PyInstaller
        print(f"✓ PyInstaller {PyInstaller.__version__} is already installed")
        return True
    except ImportError:
        print("⚙ Installing PyInstaller...")
        result = subprocess.run(
            [sys.executable, "-m", "pip", "install", "pyinstaller", "--quiet"],
            capture_output=True, text=True
        )
        if result.returncode == 0:
            print("✓ PyInstaller installed successfully")
            return True
        else:
            print(f"✗ Failed to install PyInstaller: {result.stderr}")
            return False


def check_dependencies():
    """Check and install required dependencies."""
    dependencies = ['anthropic', 'python-dotenv']
    missing = []
    
    for dep in dependencies:
        try:
            __import__(dep.replace('-', '_').replace('python_', ''))
        except ImportError:
            missing.append(dep)
    
    if missing:
        print(f"⚙ Installing missing dependencies: {', '.join(missing)}")
        for dep in missing:
            subprocess.run(
                [sys.executable, "-m", "pip", "install", dep, "--quiet"],
                capture_output=True
            )
        print("✓ Dependencies installed")
    else:
        print("✓ All dependencies are installed")


def clean_build_directories():
    """Clean previous build artifacts."""
    dirs_to_clean = ['build', 'dist', '__pycache__']
    for dir_name in dirs_to_clean:
        dir_path = Path(dir_name)
        if dir_path.exists():
            print(f"🗑 Cleaning {dir_name}/...")
            shutil.rmtree(dir_path, ignore_errors=True)
    
    # Clean __pycache__ in subdirectories
    for pycache in Path('.').rglob('__pycache__'):
        shutil.rmtree(pycache, ignore_errors=True)
    
    print("✓ Build directories cleaned")


def verify_project_structure():
    """Verify that all required files exist."""
    required_files = [
        'GUI.py',
        'backend/__init__.py',
        'backend/agent_core.py',
        'backend/config.py',
        'backend/database.py',
        'backend/mcp_tools.py',
        'backend/models.py',
        'backend/tool_executor.py',
        'frontend/__init__.py',
        'frontend/app.py',
        'frontend/chat_panel.py',
        'frontend/settings_panel.py',
        'frontend/styles.py',
        'frontend/tool_log_panel.py',
    ]
    
    missing = []
    for f in required_files:
        if not Path(f).exists():
            missing.append(f)
    
    if missing:
        print("✗ Missing required files:")
        for f in missing:
            print(f"    - {f}")
        return False
    
    print("✓ All required files present")
    return True


def build_executable():
    """Build the executable using PyInstaller."""
    print("\n" + "="*60)
    print("🔨 Building AI Coding Agent Executable...")
    print("="*60 + "\n")
    
    # Use the spec file for building
    spec_file = 'AI_Coding_Agent.spec'
    
    if not Path(spec_file).exists():
        print(f"✗ Spec file not found: {spec_file}")
        print("  Creating from command line instead...")
        
        # Build command without spec file
        cmd = [
            sys.executable, "-m", "PyInstaller",
            "--onefile",
            "--windowed",
            "--name", "AI_Coding_Agent",
            "--add-data", "backend;backend",
            "--add-data", "frontend;frontend",
            "--hidden-import", "anthropic",
            "--hidden-import", "httpx",
            "--hidden-import", "httpcore",
            "--hidden-import", "h11",
            "--hidden-import", "anyio",
            "--hidden-import", "sniffio",
            "--hidden-import", "certifi",
            "--hidden-import", "pydantic",
            "--hidden-import", "pydantic_core",
            "--hidden-import", "dotenv",
            "--hidden-import", "backend",
            "--hidden-import", "backend.mcp_tools",
            "--hidden-import", "backend.tool_executor",
            "--hidden-import", "backend.agent_core",
            "--hidden-import", "backend.models",
            "--hidden-import", "backend.config",
            "--hidden-import", "backend.database",
            "--hidden-import", "frontend",
            "--hidden-import", "frontend.app",
            "--hidden-import", "frontend.styles",
            "--hidden-import", "frontend.chat_panel",
            "--hidden-import", "frontend.settings_panel",
            "--hidden-import", "frontend.tool_log_panel",
            "--clean",
            "GUI.py"
        ]
    else:
        cmd = [sys.executable, "-m", "PyInstaller", "--clean", spec_file]
    
    print(f"Running: {' '.join(cmd[:5])}...")
    
    result = subprocess.run(cmd, capture_output=False)
    
    if result.returncode == 0:
        exe_path = Path("dist/AI_Coding_Agent.exe")
        if exe_path.exists():
            size_mb = exe_path.stat().st_size / (1024 * 1024)
            print("\n" + "="*60)
            print("✓ BUILD SUCCESSFUL!")
            print("="*60)
            print(f"\n📦 Executable created at: {exe_path.absolute()}")
            print(f"📏 Size: {size_mb:.2f} MB")
            print("\n💡 Tips:")
            print("   - Double-click the .exe to run the application")
            print("   - You can move the .exe anywhere on your system")
            print("   - Create a .env file in the same folder as the .exe")
            print("     with ANTHROPIC_API_KEY=your-key for auto-loading")
            return True
        else:
            print("✗ Build completed but executable not found")
            return False
    else:
        print("\n✗ Build failed. Check the output above for errors.")
        return False


def main():
    """Main build process."""
    print("\n" + "="*60)
    print("🤖 AI Coding Agent - Executable Builder")
    print("="*60 + "\n")
    
    # Build from the project root (this script lives in backend/)
    project_root = Path(__file__).resolve().parent.parent
    os.chdir(project_root)
    print(f"📁 Working directory: {project_root}")
    
    # Step 1: Verify project structure
    print("\n[1/4] Verifying project structure...")
    if not verify_project_structure():
        print("\n✗ Cannot proceed without required files.")
        sys.exit(1)
    
    # Step 2: Install dependencies
    print("\n[2/4] Checking dependencies...")
    check_dependencies()
    
    # Step 3: Check PyInstaller
    print("\n[3/4] Checking PyInstaller...")
    if not check_and_install_pyinstaller():
        print("\n✗ Cannot proceed without PyInstaller.")
        sys.exit(1)
    
    # Step 4: Clean and build
    print("\n[4/4] Building executable...")
    clean_build_directories()
    
    success = build_executable()
    
    if success:
        print("\n🎉 All done! Your executable is ready.")
    else:
        print("\n⚠ Build encountered issues. Please check the output above.")
        sys.exit(1)


if __name__ == "__main__":
    main()
