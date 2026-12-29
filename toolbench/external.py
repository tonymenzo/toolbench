"""Artifact-only evaluation for external orchestration systems.

Control records stay outside the worker workspace. Benchmark Python checks are
trusted code, as in ordinary Toolbench runs. No worker trajectory is fabricated.
"""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import time
import uuid
import click
from toolbench.core.benchmark import YamlBenchmark
from toolbench.core.checks import load_benchmark_checks, merged_registry
from toolbench.core.judge import RuleJudge
from toolbench.core.trajectory import Trajectory


def digest(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for part in iter(lambda:f.read(1024*1024),b''):h.update(part)
    return h.hexdigest()


def inventory(root,*,allow_internal_links=False,escaping_links='reject'):
    root=Path(root);result={}
    if root.is_symlink() or not root.is_dir():raise ValueError(f'Expected a real directory: {root}')
    for p in sorted(root.rglob('*')):
        if p.is_symlink():
            # Links inside the workspace are recorded, never followed. A
            # dangling one is accepted when its path stays inside (build tools
            # such as MG5 link optional libraries that were never built); a
            # link leaving the workspace is rejected, since a check reading it
            # could be fed files from outside. Seeded inputs are compared to
            # their hashes separately, so replacing one with any link fails.
            base=root.resolve();target=p.resolve()
            lexical=Path(os.path.normpath(p.parent.resolve()/os.readlink(p)))
            contained=target.is_relative_to(base) and lexical.is_relative_to(base)
            # A benchmark whose checks never follow links may instead have a
            # link leaving the workspace recorded (e.g. a scratch venv's
            # bin/python), declared as `external: {escaping_symlinks: record}`.
            escapes=allow_internal_links and not contained and escaping_links=='record'
            if not allow_internal_links or (not contained and not escapes):
                raise ValueError(f'Unsafe or unsupported symlink: {p}')
            entry={'symlink':str(p.readlink())}
            if escapes:entry['escapes']=True
            elif not target.exists():entry['broken']=True
            result[p.relative_to(root).as_posix()]=entry
            continue
        if p.is_file() and p.name not in JUNK and not any(x in {'.git','__pycache__','.pytest_cache'} for x in p.relative_to(root).parts):
            result[p.relative_to(root).as_posix()]=digest(p)
    return result


def write(path,value):
    path=Path(path);tmp=path.with_name(path.name+'.tmp')
    tmp.write_text(json.dumps(value,indent=2,sort_keys=True,allow_nan=False)+'\n')
    os.replace(tmp,path)


def read(path):return json.loads(Path(path).read_text())
def now():return time.time()


# Files an operating system drops into a directory someone has looked at.
JUNK={'.DS_Store','Thumbs.db','desktop.ini'}


def references(b):
    """Digests of the files a benchmark names by path, keyed by the key that
    names them. A benchmark may point outside its own directory (shared checks,
    a runtime overlay); those files are part of the task all the same."""
    def entry(path):
        path=Path(path)
        if path.is_dir():return inventory(path,allow_internal_links=True,escaping_links='record')
        return digest(path) if path.is_file() else None
    named={'checks':b.checks_module_path(),'ground_truth.dir':b.ground_truth_dir}
    for key in ('hylo','conjure'):
        block=b.cfg.get(key) if isinstance(b.cfg.get(key),dict) else {}
        named[f'{key}.runtime']=block.get('runtime')
        named[f'{key}.toolbase.profile']=(block.get('toolbase') or {}).get('profile')
        named[f'{key}.preflight.module']=(block.get('preflight') or {}).get('module')
    return {k:entry(v) for k,v in named.items() if v}


def benchmark_identity(b):
    return {'name':b.name,'version':b.version,'directory':str(b.BENCHMARK_DIR),
            'files':{str(p):inventory(p) for p in b.search_dirs}}


def task_digest(manifest):
    """One digest naming the task a run was prepared from: the benchmark's
    name, version and files, its declared dependencies, the variant and the
    prompts. It leaves out where the files sit on disk, so the same task
    prepared from two checkouts has one digest. Two runs are trials of the same
    task exactly when their digests are equal.
    """
    bench=manifest['benchmark']
    # Insertion order is the search order (child first, then the parent it
    # extends), which is part of the task; dependency roots have no order.
    document={'name':bench['name'],'version':bench['version'],'variant':manifest['variant'],
              'prompts_sha256':manifest['prompts_sha256'],
              'files':list(bench['files'].values()),
              'dependencies':sorted(json.dumps(v,sort_keys=True) for v in (manifest.get('dependencies') or {}).values())}
    # Only when the benchmark names files by path, so a run prepared before
    # these were recorded keeps its digest if its benchmark names none.
    if manifest.get('references'):document['references']=manifest['references']
    return hashlib.sha256(json.dumps(document,sort_keys=True).encode()).hexdigest()


def prepare(benchmark,run_dir,variant=None,dependency_roots=()):
    b=YamlBenchmark(benchmark);v=b.get_variant(variant or b.default_variant)
    run=Path(run_dir).resolve()
    if any(run.is_relative_to(p) for p in b.search_dirs):raise ValueError('Run must be outside benchmark sources')
    dependencies={str(Path(p).resolve()):inventory(Path(p).resolve()) for p in dependency_roots}
    if any(run.is_relative_to(Path(p)) for p in dependencies):raise ValueError('Run must be outside dependency roots')
    run.mkdir(parents=True,exist_ok=False)
    workspace=run/'workspace';v.setup_workspace(workspace)
    prompts={'system':v.read_system_prompt(),'user':v.read_user_prompt()}
    write(run/'prompts.json',prompts)
    manifest={'schema_version':'1.0','mode':'external','run_id':str(uuid.uuid4()),'kind':b.kind,'graded':b.graded,
              'benchmark':benchmark_identity(b),'references':references(b),'dependencies':dependencies,'variant':v.name,'inputs':inventory(workspace),
              'prompts_sha256':digest(run/'prompts.json'),'created_at':now(),
              'execution':{'status':'prepared','engine':None,'models':None,'config_sha256':None,
                           'started_at':None,'ended_at':None,'tokens':None,'cost_usd':None},
              'trajectory_available':False}
    manifest['task_sha256']=task_digest(manifest)
    write(run/'external-run.json',manifest)
    return manifest


def verify(run,manifest):
    b=YamlBenchmark(manifest['benchmark']['directory'])
    if benchmark_identity(b)!=manifest['benchmark']:raise ValueError('Benchmark/reference drift; prepare a new run')
    # Runs prepared before references were recorded have none to compare.
    if 'references' in manifest and references(b)!=manifest['references']:raise ValueError('Benchmark/reference drift (a file the benchmark names by path changed); prepare a new run')
    if digest(run/'prompts.json')!=manifest['prompts_sha256']:raise ValueError('Prompt drift')
    for path,expected in manifest.get('dependencies',{}).items():
        if inventory(Path(path))!=expected:raise ValueError('Benchmark dependency drift')
    policy=(b.cfg.get('external') or {}).get('escaping_symlinks','reject')
    if policy not in {'reject','record'}:raise ValueError('external.escaping_symlinks must be reject or record')
    files=inventory(run/'workspace',allow_internal_links=True,escaping_links=policy)
    if any(files.get(p)!=h for p,h in manifest['inputs'].items()):raise ValueError('Seeded input drift')
    return b,files


def evaluate(run_dir,execution_status=None):
    run=Path(run_dir).resolve()
    if (run/'.execution-lock').exists():raise ValueError('Execution is still locked; cannot evaluate active workers')
    manifest=read(run/'external-run.json')
    b,files=verify(run,manifest)
    if execution_status:
        if manifest['execution']['status']!='prepared':raise ValueError('Cannot overwrite recorded execution status')
        if execution_status not in {'completed','failed','timed_out'}:raise ValueError('Invalid external status')
        manifest['execution'].update(status=execution_status,ended_at=now(),status_source='operator_declared')
        write(run/'external-run.json',manifest)
    if manifest['execution']['status'] not in {'completed','failed','timed_out'}:raise ValueError('Execution is not finished; declare its status or use an adapter')
    if b.graded:
        judge=RuleJudge(registry=merged_registry(load_benchmark_checks(b.checks_module_path())),benchmark_dir=b.search_dirs)
        grade=judge.grade(Trajectory(),b.rubric,str(run/'workspace')).to_dict()
        # Absence of a trajectory is not evidence that a tool was unused.
        for stage in grade['stage_grades']:
            stage['evidence']=stage['evidence'].replace('tool unused:', 'tool unobserved (external execution):')
        _,after=verify(run,manifest)
        if after!=files:raise ValueError('Artifacts changed during evaluation')
        accepted=manifest['execution']['status']=='completed' and bool(grade['stages']) and all(grade['stages'].values())
    else:
        # An eval without a rubric has no rule grade. This evaluation fixes the
        # execution status and the artifacts; the judgement is its review
        # (toolbench.review), and acceptance is not a notion that applies.
        grade=None;accepted=None
    result={'schema_version':'1.0','run_id':manifest['run_id'],'evaluated_at':now(),
            'execution_status':manifest['execution']['status'],'grade':grade,'graded':b.graded,
            'accepted':accepted,
            'artifacts':files,'trajectory_available':False}
    # Append-only evaluations preserve prior grades rather than rewriting history.
    folder=run/'evaluations';folder.mkdir(exist_ok=True)
    write(folder/(str(uuid.uuid4())+'.json'),result)
    write(run/'external-result.json',result)
    return result


def workspace_changes(run_dir):
    """Files of a trial's workspace that are no longer as its first
    evaluation recorded them, as ``{added, removed, changed}``; None where
    the trial has no evaluation or its workspace cannot be listed. A trial is
    judged from its workspace, so one written in afterwards is no longer the
    trial's."""
    run=Path(run_dir)
    try:
        recorded=min((read(p) for p in (run/'evaluations').glob('*.json')),key=lambda r:r.get('evaluated_at') or 0)['artifacts']
        now_=inventory(run/'workspace',allow_internal_links=True,escaping_links='record')
    except (OSError,ValueError,KeyError):return None
    return {'added':sorted(set(now_)-set(recorded)),'removed':sorted(set(recorded)-set(now_)),
            'changed':sorted(p for p in set(now_)&set(recorded) if now_[p]!=recorded[p])}


@click.group('external')
def external():
    """Prepare and grade external workflows without agent telemetry."""

@external.command('prepare')
@click.argument('benchmark',type=click.Path(exists=True,file_okay=False))
@click.argument('run_dir',type=click.Path())
@click.option('--variant')
@click.option('--dependency-root',multiple=True,type=click.Path(exists=True,file_okay=False))
def prepare_command(benchmark,run_dir,variant,dependency_root):
    try:result=prepare(benchmark,run_dir,variant,dependency_root)
    except (ValueError,OSError) as exc:raise click.ClickException(str(exc)) from exc
    click.echo(json.dumps({'run_id':result['run_id'],'workspace':str(Path(run_dir).resolve()/'workspace'),'status':'prepared'},indent=2))

def _report(result):
    click.echo(json.dumps({k:result[k] for k in ['run_id','execution_status','accepted','grade']},indent=2))
    if not result.get('graded',True):
        click.echo('No rubric: this run is judged by a review. See `toolbench external review --help`.',err=True)
        return 0 if result['execution_status']=='completed' else 1
    return 0 if result['accepted'] else 1


@external.command('evaluate')
@click.argument('run_dir',type=click.Path(exists=True,file_okay=False))
@click.option('--execution-status',type=click.Choice(['completed','failed','timed_out']))
def evaluate_command(run_dir,execution_status):
    """Grade a finished run's artifacts with the benchmark's rubric.

    For an eval without a rubric this records the execution status and the
    artifacts; the judgement is its review.
    """
    try:result=evaluate(run_dir,execution_status)
    except (ValueError,OSError) as exc:raise click.ClickException(str(exc)) from exc
    return _report(result)

@external.command('record')
@click.argument('run_dir',type=click.Path(exists=True,file_okay=False))
def record_command(run_dir):
    """Write a Hylo run's trial.json and transcript.jsonl.gz from its native session."""
    from toolbench.external_record import write_records
    run=Path(run_dir).resolve()
    if (run/'.execution-lock').exists():raise click.ClickException('Execution is still locked; the session is still being written')
    try:trial=write_records(run)
    except (ValueError,OSError) as exc:raise click.ClickException(str(exc)) from exc
    click.echo(json.dumps({'trial_id':trial['trial_id'],'agents':trial['totals']['agents'],
                           'n_tool_calls':trial['totals']['n_tool_calls'],'tokens':trial['totals']['tokens'],
                           'cost_usd':trial['totals']['cost_usd'],'billing':trial['totals']['billing']},indent=2))


def _adapter(flavor,run_dir,config,timeout,preflight_only,toolbase_profile=None,toolbase_loadout=None,max_cost_usd=None):
    from toolbench.external_hylo import execute
    system=dict(flavor=flavor,profile=toolbase_profile,loadout=toolbase_loadout)
    if preflight_only:
        try:click.echo(json.dumps(execute(run_dir,config,timeout=timeout,preflight_only=True,**system),indent=2))
        except (ValueError,OSError,ImportError) as exc:raise click.ClickException(str(exc)) from exc
        return 0
    try:
        execute(run_dir,config,timeout=timeout,max_cost_usd=max_cost_usd,**system)
        result=evaluate(run_dir)
    except (ValueError,OSError,ImportError) as exc:raise click.ClickException(str(exc)) from exc
    return _report(result)


def _adapter_options(command):
    for option in reversed([
        click.argument('run_dir',type=click.Path(exists=True,file_okay=False)),
        click.option('--config',required=True,type=click.Path(exists=True,dir_okay=False)),
        click.option('--timeout',type=click.FloatRange(min=0,min_open=True),default=3600.,show_default=True),
        click.option('--preflight-only',is_flag=True,help="Provision and run the benchmark's preflight; no model calls, no grading."),
        click.option('--toolbase-profile',type=click.Path(exists=True,dir_okay=False),help="A Toolbase loadout file to serve the root, in place of the benchmark's: the system under test."),
        click.option('--toolbase-loadout',help="Name for --toolbase-profile (default: the file's name)."),
        click.option('--max-cost-usd',type=click.FloatRange(min=0,min_open=True),help="Stop the trial once the session's spend reaches this. An engine a subscription pays for is counted at what its tokens would cost at API prices."),
    ]):command=option(command)
    return command


@external.command('hylo')
@_adapter_options
def hylo_command(run_dir,config,timeout,preflight_only,toolbase_profile,toolbase_loadout,max_cost_usd):
    """Execute one Hylo root workflow, then grade its artifacts."""
    from toolbench.external_hylo import HYLO
    return _adapter(HYLO,run_dir,config,timeout,preflight_only,toolbase_profile,toolbase_loadout,max_cost_usd)


@external.command('conjure')
@_adapter_options
def conjure_command(run_dir,config,timeout,preflight_only,toolbase_profile,toolbase_loadout,max_cost_usd):
    """The same adapter on the `conjure` package (Hylo before its 0.3.0)."""
    from toolbench.external_hylo import CONJURE
    return _adapter(CONJURE,run_dir,config,timeout,preflight_only,toolbase_profile,toolbase_loadout,max_cost_usd)


@external.command('review')
@click.argument('run_dir',type=click.Path(exists=True,file_okay=False))
@click.option('--template','show_template',is_flag=True,help='Print the review document for this run, empty, with its guide.')
@click.option('--file','file_',type=click.Path(dir_okay=False,allow_dash=True),help='The filled review as JSON or YAML ("-" for standard input).')
def review_command(run_dir,show_template,file_):
    """Submit a written review of a finished run, or print its template.

    A review answers each axis of the eval with a verdict and a justification,
    gives the value found for each expected quantity, and lists the steps no
    tool covered and the tool defects met. Every review is kept.
    """
    import yaml
    from toolbench import review
    if show_template==bool(file_):raise click.UsageError('Give exactly one of --template and --file.')
    try:
        if show_template:
            click.echo(json.dumps(review.template(run_dir),indent=2));return 0
        text=click.get_text_stream('stdin').read() if file_=='-' else Path(file_).read_text()
        # JSON first: YAML reads a JSON number such as 1e-05 as text.
        try:document=json.loads(text)
        except ValueError:document=yaml.safe_load(text)
        record=review.submit(run_dir,document)
    except (ValueError,OSError,yaml.YAMLError) as exc:raise click.ClickException(str(exc)) from exc
    click.echo(json.dumps({'review_id':record['review_id'],'run_id':record['run_id'],
                           'axes':{k:v['verdict'] for k,v in record['axes'].items()},
                           'gaps':len(record['gaps']),'defects':len(record['defects'])},indent=2))
    return 0


@external.command('compare')
@click.argument('run_dirs',nargs=-1,type=click.Path(exists=True,file_okay=False))
@click.option('--under',type=click.Path(exists=True,file_okay=False),help='Compare every run directly under this directory, in order of start.')
@click.option('--allow-drift',is_flag=True,help='Compare runs that are not trials of one task; the result is marked.')
@click.option('--json','as_json',is_flag=True,help='Print the comparison as JSON.')
def compare_command(run_dirs,under,allow_drift,as_json):
    """Lay runs of one task side by side, in the order given, with what changed between them."""
    from toolbench import compare
    if bool(run_dirs)==bool(under):raise click.UsageError('Give run directories, or --under DIR.')
    try:
        runs=compare.runs_under(under) if under else list(run_dirs)
        result=compare.compare(runs,allow_drift=allow_drift)
    except (ValueError,OSError) as exc:raise click.ClickException(str(exc)) from exc
    click.echo(json.dumps(result,indent=2) if as_json else compare.render(result),nl=as_json)
    return 0
