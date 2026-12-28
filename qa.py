"""Offline booking workflow checks. Run python -B qa.py beside index.html.

Requires Python 3.10+, Playwright for Python and Microsoft Edge. All test data
are synthetic. Fresh in-memory browser contexts isolate every viewport.
"""
import copy
import csv
import json
from pathlib import Path
import sys

BASE = Path(__file__).resolve().parent
OUT = BASE / "evidence"
from playwright.sync_api import sync_playwright, Error

SLOTS = [(s,d,t) for s in range(3) for d in range(7) for t in range(4)]
PATTERNS = ((2,0,3,1),(1,2,2,1),(3,1,1,2))
CAPACITY = [0 if d in (2,6) else PATTERNS[s][(d+t)%4] for s,d,t in SLOTS]
INITIAL = dict(next=2,bookings=[dict(id="QY-001",s=1,d=0,t=0,tasks=[False]*3)])
VIEWPORTS = [(1440,960),(390,844),(320,720)]

def expected_capacity(bookings):
    # Recompute all available places from the independent weekly schedule.
    left = CAPACITY.copy()
    for row in bookings:
        left[SLOTS.index((row["s"],row["d"],row["t"]))] -= 1
    return left

def verify(context, width, height, out):
    page = context.new_page()
    page.set_default_timeout(3500)
    cdp = context.new_cdp_session(page)
    cdp.send("Accessibility.enable")
    state = copy.deepcopy(INITIAL)
    def check(test,label):
        out["assertions"] += 1
        if not test:
            out["failures"].append(label)
    def el(name):
        return page.locator("#"+name)
    def click(name):
        out["last_action"] = name
        el(name).click()
    def load(refresh=False):
        out["last_action"] = "reload" if refresh else "open"
        if refresh:
            page.reload()
        else:
            page.goto((BASE/"index.html").as_uri())
        page.wait_for_function("()=>!!window.Civic")
        page.evaluate("()=>document.fonts.ready")
    def verification(name):
        out["last_action"]=name
        actual = page.evaluate("""slots=>({
          records:Civic.snapshot(),
          base:slots.map(v=>Civic.base(...v)), left:slots.map(v=>Civic.left(...v))
        })""",SLOTS)
        rows = actual["records"]["bookings"]
        rows.sort(key=lambda x:x["id"])
        check(actual["records"]==state,name+" snapshot")
        target = expected_capacity(state["bookings"])
        for slot,base,remaining,got_base,got_left in zip(SLOTS,CAPACITY,target,actual["base"],actual["left"]):
            check(base==got_base, f"{name}: base {slot}")
            check(remaining==got_left and 0<=got_left<=base, f"{name}: remaining {slot}")
        check(sum(actual["left"])==sum(CAPACITY)-len(state["bookings"]),name+" weekly capacity balance")
        cards = page.evaluate("""()=>[...document.querySelectorAll('[id^="edit-QY-"]')]
            .filter(el=>el.getClientRects().length).map(el=>el.id.slice(5)).sort()""")
        check(cards==[r["id"] for r in state["bookings"]],name+" rendered cards")
        out["states"].append(dict(name=name,ids=cards,next=actual["records"]["next"],
            remaining_weekly=sum(actual["left"]),remaining_from_14h=actual["left"][2],
            remaining_to_14h=actual["left"][6],remaining_seed_9h=actual["left"][28]))
    def accessibility(name,modal=False):
        nodes = cdp.send("Accessibility.getFullAXTree")["nodes"]
        controls=[node for node in nodes if not node.get("ignored") and
            node.get("role",{}).get("value") in
            {"button","checkbox","link","combobox","radio","textbox","tab","switch","dialog"}]
        unnamed=[n for n in controls if not n.get("name",{}).get("value","").strip()]
        check(len(controls)>=3 and not unnamed,name+" accessible names")
        if modal:
            check(any(n["role"]["value"]=="dialog" for n in controls),name+" dialog role")
            check(page.evaluate("()=>!!document.activeElement.closest('dialog[open]')"),name+" focus in dialog")
        else:
            check(page.evaluate("""()=>document.documentElement.lang.startsWith('zh')
               && !!document.title.trim() && !!document.querySelector('h1')
               && !!document.querySelector('#message[role="status"]')"""),name+" document semantics")
            check(page.evaluate("""()=>{const ids=[...document.querySelectorAll('[id]')].map(el=>el.id);
                return new Set(ids).size===ids.length}"""),name+" unique IDs")
        out["accessibility"][name] = dict(controls=len(controls),unnamed=len(unnamed))
    def layout(name,save=False,modal=False):
        out["last_action"] = name
        if not modal:
            page.evaluate("window.scrollTo({top:0,left:0,behavior:'instant'})")
        page.wait_for_timeout(75)
        dims = page.evaluate("""()=> {
          const root=document.querySelector('dialog[open]') || document.body;
          const controls=[...root.querySelectorAll("button, input, select, a, [role='button']")];
          const outside=controls.filter(el=>{
            if(!el.getClientRects().length) return false;
            const box=el.getBoundingClientRect();
            return box.left<-.5 || box.right>innerWidth+.5;
          });
          return {width:innerWidth,scroll:Math.max(document.documentElement.scrollWidth,document.body.scrollWidth),
                  controls_outside:outside.length,modal_overflow:root.tagName==='DIALOG'
                    && (root.scrollWidth>root.clientWidth+1 || root.getBoundingClientRect().height>innerHeight)};
        }""")
        check(dims["width"]==width and dims["scroll"]<=width and dims["controls_outside"]==0
              and not dims["modal_overflow"],name+" layout overflow")
        out["layout"][name]=dims
        if save:
            accessibility(name,modal)
            page.screenshot(path=str(OUT/f"w{width}-{name}.png"),full_page=not modal,animations="disabled")
    def confirm():
        click("confirm")
        el("confirm").wait_for(state="hidden")
    def submit():
        click("submit")
        confirm()
    def slots(s,d):
        target=expected_capacity(state["bookings"])
        for t in range(4):
            check(el("slot"+str(t)).is_disabled()==(target[SLOTS.index((s,d,t))]==0),
                  f"slot status {s,d,t}")
    def conflict(phrase):
        check(phrase in el("message").inner_text(),"missing "+phrase)

    load()
    page.evaluate("localStorage.setItem('qa.local.sentinel','keep')")
    materials=BASE/"input"
    if width==1440 and (materials/"fixture.json").exists() and (materials/"slots.csv").exists():
        fixture=json.loads((materials/"fixture.json").read_text(encoding="utf-8-sig"))
        check(fixture==json.loads(el("fixture").text_content()),"embedded and supplied fixture match")
        with (materials/"slots.csv").open(encoding="utf-8-sig",newline="") as stream:
            rows=list(csv.DictReader(stream))
        check(len(rows)==84,"CSV slot count")
        rows.sort(key=lambda row: tuple(int(row[k]) for k in ("s","d","t")))
        for slot,row,base,left in zip(SLOTS,rows,CAPACITY,expected_capacity(INITIAL["bookings"])):
            check(tuple(int(row[k]) for k in ("s","d","t","capacity","reserved","remaining"))
                  ==(*slot,base,base-left,left),f"CSV schedule {slot}")
        out["input_rows_verified"]=len(rows)
    verification("initial")
    layout("start",True)
    check(el("submit").is_disabled(),"no selection blocks submit")
    for s in range(3):
        click("svc"+str(s))
        for d in range(7):
            check(el("day"+str(d)).is_disabled()==(d in (2,6)),f"closed days {s,d}")
            if d not in (2,6):
                click("day"+str(d))
                slots(s,d)
    click("svc0")
    click("day0")
    verification("calendar_browsing")
    click("slot0")
    submit()
    conflict("时段冲突")
    verification("blocked_by_existing_booking")
    click("slot2")
    click("submit")
    check("市民卡申领" in page.locator("dialog[open]").inner_text() and
          "14:00" in page.locator("dialog[open]").inner_text(),"confirmation details")
    layout("confirm",True,True)
    page.keyboard.press("Escape")
    el("confirm").wait_for(state="hidden")
    verification("escape_without_saving")
    el("submit").press("Enter")
    el("confirm").wait_for(state="visible")
    el("confirm").press("Enter")
    el("confirm").wait_for(state="hidden")
    state["next"]=3
    new = dict(id="QY-002",s=0,d=0,t=2,tasks=[False]*3)
    state["bookings"].append(new)
    verification("created")
    check(el("submit").is_disabled(),"clear slot after creation")
    layout("two_cards")
    click("svc0")
    click("day0")
    click("slot3")
    submit()
    conflict("同一事项同日")
    verification("duplicate_service_same_day")
    el("task-QY-002-0").press("Space")
    new["tasks"][0]=True
    verification("checklist")
    click("edit-QY-002")
    check(el("slot2").is_disabled(),"edit disallows original slot")
    check(el("svc1").is_disabled() and el("svc2").is_disabled(),"service lock")
    click("abort")
    verification("aborted_edit")
    click("edit-QY-002")
    click("slot0")
    submit()
    conflict("时段冲突")
    check(el("abort").is_visible(),"edit retained on conflict")
    verification("reschedule_rollback")
    layout("failed_edit")
    click("day1")
    click("slot2")
    submit()
    new["d"]=1
    verification("moved")
    check(el("task-QY-002-0").is_checked(),"checklist after move")
    click("svc0")
    click("day1")
    slots(0,1)
    layout("moved",True)
    load(True)
    verification("persisted_move_and_checklist")
    check(el("task-QY-002-0").is_checked(),"checklist persisted")
    # A separate day permits the same service. Its checklist must remain independent.
    click("svc0")
    click("day0")
    click("slot2")
    submit()
    third=dict(id="QY-003",s=0,d=0,t=2,tasks=[False]*3)
    state["bookings"].append(third)
    state["next"]=4
    verification("independent_same_service_another_day")
    el("task-QY-003-1").press("Space")
    third["tasks"][1]=True
    verification("independent_tasks")
    el("task-QY-003-1").press("Space")
    third["tasks"][1]=False
    verification("task_unticked")
    click("edit-QY-003")
    click("slot3")
    submit()
    third["t"]=3
    verification("same_day_reschedule_excludes_self")
    layout("three_cards")
    click("cancel-QY-003")
    confirm()
    state["bookings"].remove(third)
    verification("third_released")
    click("cancel-QY-002")
    click("dismiss")
    verification("cancel_dismissed")
    click("cancel-QY-002")
    confirm()
    state["bookings"].remove(new)
    verification("cancelled_and_released")
    click("svc0")
    click("day1")
    slots(0,1)
    click("cancel-QY-001")
    confirm()
    state["bookings"].clear()
    verification("all_released")
    layout("empty")
    load(True)
    verification("empty_persisted")
    click("restore")
    click("dismiss")
    verification("restore_dismissed")
    click("restore")
    confirm()
    state=copy.deepcopy(INITIAL)
    verification("restored")
    load(True)
    verification("restored_persisted")
    check(page.evaluate("localStorage.getItem('qa.local.sentinel')==='keep'"),"unrelated storage preserved")
    check(el("submit").is_disabled(),"restored selection clear")
    slots(0,0)
    if width==1440:
        # Deny storage in this ephemeral tab only. A blocked store should
        # not prevent creating, reading or cancelling a booking in memory.
        page.add_init_script("""Object.defineProperty(window,'localStorage',{
             get(){throw new DOMException('Storage denied','SecurityError')}})""")
        load(True)
        check(page.evaluate("""()=>{try { void window.localStorage;return false; }
            catch(e){return e.name==='SecurityError'}}"""),"storage blocked")
        click("slot2")
        submit()
        state["bookings"].append(dict(id="QY-002",s=0,d=0,t=2,tasks=[False]*3))
        state["next"]=3
        verification("memory_only_created")
        click("cancel-QY-002")
        confirm()
        state["bookings"].pop()
        verification("memory_only_cancelled")
    out["last_action"]="done"

def main():
    OUT.mkdir(exist_ok=True)
    report=dict(offline=True,weekly_capacity=sum(CAPACITY),slots=len(CAPACITY),
                service_capacity=[sum(CAPACITY[i:i+28]) for i in range(0,84,28)],
                external_requests=0,page_errors=0,layouts=[])
    def on_request(req):
        if req.url.startswith(("https:","http:","ws:","wss:")):
            report["external_requests"]+=1
    def on_error(_):
        report["page_errors"]+=1
    with sync_playwright() as pw:
        browser=pw.chromium.launch(channel="msedge",headless=True)
        report["browser"]="Edge "+browser.version
        for w,h in VIEWPORTS:
            row=dict(width=w,height=h,assertions=0,states=[],layout={},accessibility={},failures=[])
            report["layouts"].append(row)
            context=browser.new_context(viewport=dict(width=w,height=h),is_mobile=w<600,has_touch=w<600,
                       locale="zh-CN",device_scale_factor=1,reduced_motion="reduce",offline=True)
            context.on("request",on_request)
            context.on("weberror",on_error)
            try:
                verify(context,w,h,row)
            except Error as err:
                row["failures"].append(type(err).__name__+" at "+row.get("last_action","setup"))
                print(row["failures"][-1])
            finally:
                context.close()
            print(w,row["assertions"],len(row["states"]),row["failures"][:10],flush=True)
        browser.close()
    report["assertions"]=sum(x["assertions"] for x in report["layouts"])
    report["passed"]=not any(x["failures"] for x in report["layouts"]) and not (
        report["external_requests"] or report["page_errors"])
    (OUT/"verification.json").write_text(json.dumps(report,indent=2,ensure_ascii=False)+"\n",encoding="utf8")
    print({k:v for k,v in report.items() if k!="layouts"})
    return int(not report["passed"])

if __name__=="__main__":
    sys.exit(main())
