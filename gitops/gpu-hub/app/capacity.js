"use strict";

async function renderCapacity() {
  const page = $("capacity");
  const session = key;
  const title = element("div", null, "line");
  title.append(element("h1", "Machines"), button("Refresh", renderCapacity));
  page.replaceChildren(title);
  try {
    const report = await api("GET", "capacity");
    if (key !== session || !page.contains(title)) return;
    const fleet = latest.machines;
    const mine = fleet.filter(m => m.mine && !latest.me.agent);
    const date = value => new Date(value * 1000).toLocaleString();
    const graph = element("section", null, "chart");
    const bars = element("div", null, "history");
    const info = element("p", "Select an hour for details.", "soft");
    const max = Math.max(1, fleet.length, ...report.series.map(p => p.busy + p.idle));
    for (const point of report.series) {
      const bar = element("div", null, point.samples ? "" : "missing");
      const detail = point.samples ? point.busy+" busy · "+point.idle+" idle · "+point.samples+" samples" : "No observations";
      bar.title = date(point.time)+" · "+detail;
      bar.setAttribute("aria-label", bar.title);
      bar.setAttribute("role", "img");
      bar.tabIndex = 0;
      bar.onclick = bar.onfocus = bar.onmouseenter = () => { info.textContent = bar.title; };
      for (const amount of [point.busy, point.idle]) {
        const segment = element("i");
        segment.style.height = (100 * amount / max) + "%";
        bar.append(segment);
      }
      bars.append(bar);
    }
    const legend = element("p");
    legend.append(element("b","● Busy","running"),"   ",element("b","● Idle","free"),"   ·   Average cards per hour, last 24 hours");
    graph.append(element("h2","Pool activity"),legend,bars,info);
    const hardware = element("section");
    hardware.append(element("h2","Device inventory"),table(
      ["Machine","GPU","VRAM","Compute","Driver","Job RAM","GFLOP/s","Credits/h","State","Note"],
      fleet.map(m => [m.name,m.gpu,m.gpu_gib+" GiB",m.compute_capability||"—",m.driver||"—",m.memory_gib+" GiB",m.gflops||"—",m.credits_per_hour,m.state,m.note])
    ));
    const history = element("section");
    history.append(element("h2","Availability over seven days"),
      element("p","Five-minute observations. Same-hour idle compares this hour with previous days. Energy estimates use available whole-device power readings, including idle time.", "soft"));
    const rate = element("input");
    rate.type = "number"; rate.min = "0"; rate.step = "any"; rate.placeholder = "Cost per kWh";
    rate.setAttribute("aria-label","Local currency per kWh");
    const summary = element("div");
    function summarize() {
      const price = rate.valueAsNumber;
      summary.replaceChildren(table(["Machine","Samples","Online","Idle","Same-hour idle","Energy","Estimated cost"],report.history.map(h=>[
        h.machine,h.samples,h.online_pct+"%",h.idle_pct+"%",
        h.samples>=288 && h.same_hour_idle_pct!=null ? h.same_hour_idle_pct+"%" : "Collecting",
        h.kwh==null ? "—" : h.kwh+" kWh",
        h.kwh!=null && price>=0 ? (h.kwh*price).toFixed(2) : "—"
      ])));
    }
    rate.oninput = summarize;
    summarize();
    history.append(rate,summary);
    const booking = element("section");
    booking.append(element("h2","Reservations"),
      element("p","Only a machine’s owner can book it. At the start, other pool jobs on the card are interrupted and queued again. A booking cannot override pauses, lending restrictions or work outside the pool.", "soft"));
    if (mine.length) {
      const form = element("form");
      function field(label, control) {
        const wrapper = element("label",label);
        wrapper.append(control); form.append(wrapper);
        control.required = true;
        return control;
      }
      const machine = field("Machine",element("select"));
      const member = field("Reserve for",element("select"));
      for (const m of mine) machine.append(new Option(m.name,m.name));
      for (const person of latest.people) member.append(new Option(person.name,person.name));
      member.value = latest.me.name;
      const start = field("Start (local)",element("input"));
      start.type="datetime-local";
      const duration = field("Minutes",element("input"));
      duration.type="number"; duration.min="1"; duration.max="1440"; duration.value="60";
      const send = element("button","Reserve","main");
      const error = element("p",null,"error");
      error.hidden=true; error.setAttribute("role","alert");
      form.append(send);
      form.onsubmit=async event=>{
        event.preventDefault();
        const starts = new Date(start.value).getTime()/1000;
        if (!confirm("Reserve "+machine.value+" for "+member.value+" and interrupt other pool work at "+date(starts)+"?")) return;
        send.disabled=true;
        try {
          await api("POST","capacity",{machine:machine.value,member:member.value,starts,ends:starts+duration.valueAsNumber*60});
          await refresh(); await renderCapacity();
        } catch (e) { error.hidden=false; error.textContent=e.message; }
        finally { send.disabled=false; }
      };
      booking.append(form,error);
    }
    booking.append(report.reservations.length ? table(["Machine","Member","Start","End","Action"],
      report.reservations.map(r=>[r.machine,r.member,date(r.starts),date(r.ends),
        mine.some(m=>m.name===r.machine) ? button("Release",async()=>{
          if (confirm("Release this reservation?")) {
            await api("DELETE","capacity/"+r.id);
            await renderCapacity();
          }
        }) : "—"
      ])) : element("p","No current or upcoming reservations.","empty soft"));
    const ledger=element("section");
    ledger.append(element("h2","Lending credits · past seven days"),
      element("p","Non-cash credits earned from other members. Hours are GPU execution time.","soft"),
      report.contributions.length ? table(["Machine","Day (UTC)","Hours","Credits"],report.contributions.map(r=>[r.machine,r.day,r.hours,r.credits])) : element("p","No lending activity yet."));
    page.append(hardware,booking,graph,history,ledger);
  } catch (e) { if (key===session) page.append(element("p",e.message,"error")); }
}
