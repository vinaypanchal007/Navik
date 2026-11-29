import { useEffect, useState } from 'react'
import {
  Blocks, Bug, CodeXml, Command, FileCode2, FolderOpen, Download, Globe2, Menu, Moon,
  PanelsTopLeft, Play, ShieldCheck, Sparkles, Sun, Terminal, X,
} from 'lucide-react'
import { NavikLogo } from '../components/ui/NavikLogo.tsx'
import { AppLink } from '../components/ui/AppLink.tsx'
import { useThemeStore } from '../store/useThemeStore.ts'
import './landing.css'

const copyrightYear = new Date().getFullYear()
const tagline = 'Navigate. Build. Create.'
const introDuration = 2200

function LaunchIntro() {
  return (
    <div className="launch-intro">
      <div className="launch-brand">
        <svg className="launch-mark" viewBox="0 0 120 120" aria-hidden="true">
          <path d="M14 61 L43 30 L43 88 L14 61Z" fill="#6366F1" />
          <path d="M106 59 L77 90 L77 32 L106 59Z" fill="#A5B4FC" />
          <path d="M43 30 L77 66 L77 90 L43 54Z" fill="#FFFFFF" />
        </svg>
        <p className="launch-name">Navik</p>
        <p className="launch-phrase">From imagination to implementation.</p>
        <p className="launch-tagline">{tagline}</p>
      </div>
    </div>
  )
}

const navigation = [['Features', '#features'], ['How it works', '#how-it-works'], ['About', '#about']] as const

const features = [
  [Sparkles, 'Agentic coding', 'Describe a task in plain language. Navik can explain code, draft changes, and ask for approval before editing existing files.'],
  [PanelsTopLeft, 'Integrated workspace', 'Organize projects, browse files in Explorer, and edit your code with Monaco.'],
  [Terminal, 'Multi-language execution', 'Run supported languages, including Python and JavaScript, in Docker-based execution environments.'],
  [Bug, 'Intelligent debugging', 'Ask Navik to analyze errors, propose fixes, and retest with approval. Step through Python with the built-in debugger.'],
  [Globe2, 'Application preview', 'Start a supported web preview for a saved project and open it from the Ports panel.'],
  [Download, 'Local export', 'Download the open file or export a project ZIP.'],
  [Blocks, 'Dependency management', 'Review the requested packages and approve installations for supported dependency managers.'],
  [ShieldCheck, 'Private workspaces', 'Sign in to access your own projects, files, and conversation history.'],
] as const

const steps = [
  ['Describe your idea.', 'Tell Navik what you want to create in natural language.'],
  ['Build with Navik.', 'Generate and refine code in the same workspace where you manage your project.'],
  ['Run, debug and improve.', 'Execute supported applications, inspect the results, and iterate on what you find.'],
] as const

const roadmap = [
  'MCP connectivity', 'External tool integrations', 'Advanced codebase intelligence',
  'Semantic code search', 'Retrieval-augmented generation', 'Persistent agent memory', 'Advanced task planning',
]

const demoModes = ['Workspace', 'Run & Debug', 'Preview'] as const
type DemoMode = typeof demoModes[number]

function ProductShowcase() {
  const [mode, setMode] = useState<DemoMode>('Workspace')
  return (
    <figure id="showcase" className="showcase landing-width" aria-labelledby="showcase-caption">
      <figcaption id="showcase-caption" className="showcase-caption">
        <span><Command size={15} aria-hidden="true" /> Inside Navik</span>
        <span>Illustrative demo · Sample project</span>
      </figcaption>
      <div className="demo-frame">
        <div className="demo-chrome">
          <span><NavikLogo size={25} label="" /> Navik</span>
          <span className="demo-chrome-title">Atlas · Workspace</span>
          <span className="demo-dots" aria-hidden="true"><i /><i /><i /></span>
        </div>
        <div className="demo-body">
          <aside className="demo-explorer" aria-label="Illustrated project files">
            <span className="demo-kicker">Explorer</span>
            <span><FolderOpen size={14} /> atlas</span>
            <span className="demo-selected"><FileCode2 size={14} /> app.py</span>
            <span><CodeXml size={14} /> index.html</span>
            <span><FileCode2 size={14} /> handlers.py</span>
            <span><FileCode2 size={14} /> README.md</span>
          </aside>
          <div className="demo-work">
            <div className="demo-file"><FileCode2 size={14} /> app.py <span>Python</span></div>
            <div className="demo-code" aria-label="Sample Python code">
              <div><i>1</i><code><b>from</b> http.server <b>import</b> HTTPServer</code></div>
              <div><i>2</i><code><b>from</b> handlers <b>import</b> AtlasHandler</code></div>
              <div><i>3</i><code /></div>
              <div><i>4</i><code><em># Serve the workspace preview locally.</em></code></div>
              <div><i>5</i><code>server = HTTPServer(</code></div>
              <div><i>6</i><code>    (<strong>"127.0.0.1"</strong>, <strong>8000</strong>), AtlasHandler</code></div>
              <div><i>7</i><code>)</code></div>
              <div><i>8</i><code>server.<mark>serve_forever</mark>()</code></div>
            </div>
            <div id="navik-demo-detail" className="demo-detail">
              <span className="demo-kicker">{mode === 'Workspace' ? 'Terminal' : mode}</span>
              {mode === 'Workspace' && <><code><em>$</em> python app.py</code><code><i /> Listening on 127.0.0.1:8000</code></>}
              {mode === 'Run & Debug' && <><code><Bug size={14} /> Python pdb · Paused at prompt</code><code>&gt; app.py:5 · server = HTTPServer(</code></>}
              {mode === 'Preview' && <><code><Globe2 size={14} /> Ports · 8000 · Ready</code><code>Atlas · Local application preview</code></>}
            </div>
          </div>
          <aside className="demo-chat" aria-label="Illustrative Navik conversation">
            <span className="demo-kicker"><Sparkles size={14} /> Navik chat</span>
            <p className="demo-question">Build a small Python server for the Atlas preview.</p>
            <div className="demo-answer"><NavikLogo size={25} label="" /><p>I drafted a local preview server in <code>app.py</code>. Review the proposed changes before applying them.</p></div>
          </aside>
        </div>
      </div>
      <div className="demo-modes" role="group" aria-label="Explore illustrated capabilities">
        {demoModes.map(value => <button key={value} type="button" aria-pressed={mode === value} aria-controls="navik-demo-detail"
          onClick={() => setMode(value)}>{value}</button>)}
      </div>
    </figure>
  )
}

export function LandingPage({ status }: { status: 'authenticated' | 'unauthenticated' | 'checking' }) {
  const [menu, setMenu] = useState(false)
  const [showIntro, setShowIntro] = useState(() => (
    !window.location.hash &&
    window.matchMedia('(prefers-reduced-motion: no-preference)').matches
  ))
  const theme = useThemeStore(state => state.theme)
  const toggle = useThemeStore(state => state.toggleTheme)
  const authenticated = status === 'authenticated'
  const primary = authenticated ? '/app' : '/login'
  const label = authenticated ? 'Open Navik' : 'Use Navik'

  useEffect(() => {
    if (!showIntro) return
    const motion = window.matchMedia('(prefers-reduced-motion: reduce)')
    const finish = () => setShowIntro(false)
    const timeout = window.setTimeout(finish, introDuration)
    motion.addEventListener('change', finish)
    return () => {
      window.clearTimeout(timeout)
      motion.removeEventListener('change', finish)
    }
  }, [showIntro])

  return (
    <>
      {showIntro && <LaunchIntro />}
      <div className="landing" inert={showIntro}>
      <a href="#main-content" className="landing-skip">Skip to content</a>
      <header className="landing-header">
        <div className="landing-width landing-navbar">
          <a className="landing-brand" href="#top" aria-label="Navik home"><NavikLogo size={34} label="" /><span>navik</span></a>
          <nav className="landing-desktop-nav" aria-label="Main navigation">
            {navigation.map(([name, href]) => <a key={href} href={href}>{name}</a>)}
          </nav>
          <div className="landing-nav-actions">
            <button className="landing-icon-button" type="button" onClick={toggle}
              aria-label={theme === 'light' ? 'Switch to dark theme' : 'Switch to light theme'}
              title={theme === 'light' ? 'Switch to dark theme' : 'Switch to light theme'}>
              {theme === 'light' ? <Moon size={17} /> : <Sun size={18} />}
            </button>
            {!authenticated && <AppLink href="/login" className="landing-login">Log in</AppLink>}
            <AppLink href={primary} className="landing-button landing-primary landing-nav-cta">{label}</AppLink>
            <button className="landing-icon-button landing-menu-toggle" type="button" aria-expanded={menu}
              aria-controls="landing-mobile-nav" aria-label={menu ? 'Close navigation' : 'Open navigation'}
              onClick={() => setMenu(value => !value)}>{menu ? <X size={20} /> : <Menu size={20} />}</button>
          </div>
        </div>
        <nav id="landing-mobile-nav" className="landing-mobile-nav landing-width" aria-label="Mobile navigation" hidden={!menu}
          onKeyDown={event => { if (event.key === 'Escape') {
            setMenu(false)
            document.querySelector<HTMLButtonElement>('.landing-menu-toggle')?.focus()
          } }}>
          {navigation.map(([name, href]) => <a key={href} href={href} onClick={() => setMenu(false)}>{name}</a>)}
          {!authenticated && <AppLink href="/login">Log in</AppLink>}
          <AppLink href={primary}>{label}</AppLink>
        </nav>
      </header>
      <main id="main-content" tabIndex={-1}>
        <section id="top" className="landing-hero landing-width">
          <p className="landing-eyebrow"><NavikLogo size={23} label="" /> Introducing Navik</p>
          <h1>From imagination<br className="hero-break" /> to implementation.</h1>
          <p className="hero-description">Your intelligent coding companion. Build, execute, debug and create software in one AI-powered workspace.</p>
          <div className="hero-actions">
            <AppLink href={primary} className="landing-button landing-primary">{label}</AppLink>
            <a href="#showcase" className="landing-button landing-secondary">Explore Navik</a>
          </div>
          <p className="hero-tagline">{tagline}</p>
        </section>
        <ProductShowcase />
        <section id="features" className="landing-section landing-width">
          <p className="landing-section-label">Features</p>
          <h2>Everything you need to build.</h2>
          <div className="feature-grid">
            {features.map(([Icon, title, description]) => <article key={title}>
              <Icon size={20} aria-hidden="true" />
              <h3>{title}</h3>
              <p>{description}</p>
            </article>)}
          </div>
        </section>
        <section id="how-it-works" className="landing-section landing-width workflow">
          <p className="landing-section-label">How it works</p>
          <h2>From idea to running code.</h2>
          <ol>
            {steps.map(([title, description], index) => <li key={title}>
              <span className="workflow-number" aria-hidden="true">{index + 1}</span>
              <h3>{title}</h3><p>{description}</p>
            </li>)}
          </ol>
        </section>
        <section id="about" className="landing-section landing-width landing-about">
          <div><p className="landing-section-label">About Navik</p><h2>A new way to build software.</h2></div>
          <div className="about-copy">
            <p>Navik brings AI-assisted coding, project management, execution, and debugging into one workspace. It’s an independent project exploring how coding agents can help developers turn ideas into working applications.</p>
            <p>You stay in control of important actions, from approving proposed edits to deciding what runs in your workspace.</p>
          </div>
        </section>
        <section className="landing-width landing-roadmap">
          <div><h2>What’s next for Navik</h2><p>Upcoming capabilities</p></div>
          <ul>{roadmap.map(item => <li key={item}>{item}</li>)}</ul>
        </section>
        <section className="landing-width landing-final">
          <NavikLogo size={48} label="" />
          <h2>Your next project starts here.</h2>
          <p>Bring your ideas into a workspace designed for building with AI.</p>
          <AppLink href={primary} className="landing-button landing-primary"><Play size={15} aria-hidden="true" /> {label}</AppLink>
        </section>
      </main>
      <footer className="landing-footer landing-width">
        <div className="landing-footer-brand"><a href="#top" aria-label="Navik home" className="landing-brand"><NavikLogo size={29} label="" /><span>navik</span></a><span>Navigate. Build. Create.</span></div>
        <div className="landing-footer-bottom">
          <span>© {copyrightYear} Navik.</span>
          <span>Designed &amp; developed by Vinay Panchal.
            <a className="landing-icon-button" href="https://github.com/vinaypanchal007" target="_blank" rel="noopener noreferrer"
              title="Vinay Panchal on GitHub" aria-label="Vinay Panchal on GitHub (opens in a new tab)"><svg width="18" height="18" viewBox="0 0 19 19" aria-hidden="true"><use href={`${import.meta.env.BASE_URL}icons.svg#github-icon`} /></svg></a>
          </span>
        </div>
      </footer>
      </div>
    </>
  )
}
