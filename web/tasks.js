(() => {
  "use strict";
  const get = id => document.getElementById(id);
  const dialog = get("tasks"), body = get("task-body"), nav = get("task-nav");
  const time = get("tasks-time"), count = get("tasks-count"), alert = get("tasks-alert");
  const tabs = {active:"Сейчас",queue:"Очередь",history:"История",sources:"Источники",tiles:"Тайлы",server:"Сервер"};
  const labels = {
    complete:"Завершено", interrupted:"Прервано", failed:"Ошибка", error:"Ошибка",
    active:"Работает", running:"В работе", inactive:"Остановлено", activating:"Запуск",
    deactivating:"Остановка", reloading:"Перезапуск", checking:"Проверка", queued:"В очереди",
    waiting:"Ожидает", downloaded:"Загружено", updated:"Обновлено", reused:"Проверено",
    retry:"Ожидает повтора",local:"Локальный файл",downloading:"Загрузка"
  };
  let tab = "active", data, timer, request;
  const stamp = t => t ? new Date(t*1000).toLocaleString("ru-RU") : "—";
  const duration = seconds => !Number.isFinite(seconds) || seconds<0 ? "—" : [Math.floor(seconds/3600), Math.floor(seconds/60)%60, Math.floor(seconds)%60]
    .map(x => String(x).padStart(2,"0")).join(":");
  const bytes = n => n >= 2**30 ? (n/2**30).toFixed(1)+" ГиБ" : (n/2**20).toFixed(1)+" МиБ";
  function node(parent, tag, text, cls="") {
    const child = document.createElement(tag);
    child.className = cls;
    child.textContent = text;
    parent.append(child);
    return child;
  }
  function card(name, mark="", bad=false) {
    const box = node(body,"section","","task-card");
    const top = node(box,"div","","task-name");
    node(top,"strong",name);
    node(top,"span",mark,"task-mark"+(bad?" bad":""));
    return box;
  }
  function stateCard(name, state) {
    return card(name,labels[state] || "Нет данных",["failed","error","interrupted","inactive"].includes(state));
  }
  const detail = (box,...parts) => {
    const text = parts.filter(Boolean).join("  ·  ");
    if (text) node(box,"div",text,"task-detail");
  };
  function diskRow(box, name, disk) {
    const row = node(box,"div","","task-disk");
    const line = node(row,"div","","task-name");
    node(line,"strong",name);
    if (disk.free == null) {
      node(line,"span",disk.state==="unmounted" ? "Не подключён" : "Нет данных","task-mark bad");
      return;
    }
    const label = {warning:"Мало места · ",critical:"Критично · "}[disk.state] || "";
    row.dataset.state = disk.state;
    node(line,"span",label+disk.percent+"% занято","task-mark");
    const bar = node(row,"progress","");
    bar.max = 100;
    bar.value = disk.percent;
    bar.setAttribute("aria-label","Занято на "+name);
    detail(row,"Свободно "+bytes(disk.free)+" из "+bytes(disk.total));
  }
  function render() {
    if (!data) return;
    for (const button of nav.children) {
      button.setAttribute("aria-pressed",String(tab===button.value));
      button.textContent = tabs[button.value]+(button.value==="queue" ? " ("+data.queue.length+")" : "");
    }
    const missing = data.unavailable;
    alert.hidden = !missing.length;
    alert.textContent = "Нет данных: "+missing.join(", ");
    body.replaceChildren();
    if (tab==="active") {
      if (!data.active.length) detail(card(missing.length ? "Задач не обнаружено" : "Нет активных расчётов"),
        data.queue.length ? "Загляните в очередь" : "Карта и туннель показаны в разделе «Сервер»");
      for (const t of data.active) {
        const box = card(t.title,t.seconds!=null ? duration(t.seconds) : "В работе");
        node(box,"div",t.phase+(t.basin?" · ID "+t.basin:""));
        if (t.goal>0 && t.done!=null) {
          const bar = node(box,"progress","");
          bar.max=t.goal; bar.value=t.done; bar.setAttribute("aria-label",t.phase);
          detail(box,t.done+" / "+t.goal+" "+t.units, (100*t.done/t.goal).toFixed(1)+"%",
                 "осталось "+Math.max(0,t.goal-t.done-(t.phase==="Ранжирование"?t.failed||0:0)));
        }
        detail(box, t.total && t.completed!=null ? "Готово бассейнов "+t.completed+" из "+t.total : "",
               t.failed ? "ошибок "+t.failed : "",t.eta!=null ? "осталось ≈ "+duration(t.eta) : "");
        detail(box,t.memory!=null ? "RAM "+bytes(t.memory) : "",t.cpu_seconds!=null ? "CPU "+duration(t.cpu_seconds) : "",
               t.updated ? "этап обновлён "+stamp(t.updated) : "");
        if (t.events?.length) node(box,"div",t.events.join("\n"),"task-log");
      }
    } else if (tab==="queue" || tab==="history") {
      if (!data[tab].length) card(tab==="history" ? "Нет записей" : "Очередь пуста");
      for (const t of data[tab]) {
        const box = stateCard((t.id ? "#"+t.id+" · " : "")+t.title,t.state);
        detail(box,t.at && stamp(t.at), t.seconds>=0 && t.seconds!=null ? duration(t.seconds) : "",t.reason,
               t.retry_at && "повтор после "+stamp(t.retry_at));
      }
    } else if (tab==="sources") {
      card("Общий кэш Geofabrik",data.cache_enabled?"Включён":"Отключён",!data.cache_enabled);
      for (const s of data.sources) detail(stateCard(s.name,s.state),
        "Снимок "+stamp(s.snapshot),s.checked && "проверка "+stamp(s.checked),s.size && bytes(s.size),
        s.attempt && "попытка "+s.attempt+" из "+s.attempts,
        s.reason && (["checking","downloading"].includes(s.state) ? "ранее — " : "")+s.reason,
        s.retry_at && "следующая попытка "+stamp(s.retry_at));
    } else if (tab==="tiles") {
      const t=data.tiles;
      if (t.active!=null) detail(card("Построение тайлов","В очереди "+(t.waiting??"—")),
        "Строится "+t.active, "с запуска HIT "+t.hit,"MISS "+t.miss,"ошибок "+t.failed);
      for (const [label,row] of [["exje-bkp",t.local],["exje · Nginx",t.edge]]) {
        if (row?.total==null) {card(label,"Нет свежих данных",true);continue;}
        const box=card(label,row.total+" за минуту");
        detail(box,"HIT "+row.hits+(row.total?" ("+Math.round(100*row.hits/row.total)+"%)":""),
               "ошибок "+row.errors,row.mean_ms+" мс",row.cache!=null && "кэш "+bytes(row.cache));
        if (row.day?.total!=null) detail(box,"За 24 ч "+row.day.total,"HIT "+row.day.hits,"ошибок "+row.day.errors);
      }
    } else {
      const s=data.server;
      const box = card("exje-bkp",s.cpu_percent!=null?"CPU "+s.cpu_percent+"%":"");
      if (s.ram_total) detail(box,"RAM "+bytes(s.ram_used)+" / "+bytes(s.ram_total));
      if (s.disks) {
        for (const [name,disk] of Object.entries(s.disks)) diskRow(box,name,disk);
      } else if (s.ssd_free!=null && s.nod_free!=null) {
        detail(box,"Свободно на SSD "+bytes(s.ssd_free),"на NOD "+bytes(s.nod_free));
      }
      stateCard("Сервер карты",s.map);
      stateCard("SSH-туннель",s.tunnel);
      stateCard("Планировщик Garmin",s.daemon);
    }
  }
  for (const [id,label] of Object.entries(tabs)) {
    const button=node(nav,"button",label);
    button.value=id;
    button.onclick=()=>{tab=id;render();body.parentElement.scrollTop=0;};
  }
  async function poll() {
    clearTimeout(timer);
    request?.abort();
    const ctrl = request = new AbortController();
    const limit = setTimeout(()=>ctrl.abort(),8000);
    try {
      const response=await fetch("tasks.json",{cache:"no-store",signal:ctrl.signal});
      if (!response.ok) throw Error();
      const next=await response.json();
      if (request!==ctrl) return;
      if (next.schema!==1) throw Error();
      data=next;
      const stale=Date.now()/1000-next.generated_at>25;
      count.textContent=stale || (!next.active_count && next.unavailable.some(x=>["Службы","Службы пользователя","Garmin"].includes(x))) ? "?" : String(next.active_count);
      time.classList.toggle("bad",stale);
      time.textContent=(stale?"Данные устарели · ":"Обновлено ")+stamp(next.generated_at);
      if (dialog.open) render();
    } catch {
      if (request!==ctrl) return;
      count.textContent="?";
      time.classList.add("bad");
      time.textContent="Нет связи с монитором"+(data?" · последние данные "+stamp(data.generated_at):"");
    } finally {
      clearTimeout(limit);
      if (request===ctrl && !document.hidden) timer=setTimeout(poll, dialog.open?5000:60000);
    }
  }
  get("tasks-open").onclick=()=>{dialog.showModal();render();poll();};
  get("tasks-close").onclick=()=>dialog.close();
  dialog.onclose=()=>{clearTimeout(timer);timer=setTimeout(poll,60000);};
  dialog.onclick=e=>{
    const r=dialog.getBoundingClientRect();
    if(e.target===dialog && (e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)) dialog.close();
  };
  document.addEventListener("visibilitychange",()=>{clearTimeout(timer);if(!document.hidden) poll();});
  if (!document.hidden) poll();
})();
