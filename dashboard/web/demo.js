// This exhibit is entirely fictional. It is never merged with a local archive.
function makeExhibit() {
  const tools = ['Codex','Claude Code','Cursor','Obsidian','Gemini CLI','Windsurf','本地笔记'];
  const projects = ['潮汐图书馆','月面观测站','玻璃花房','海岸电台','森林档案馆','群岛地图','流星博物馆'];
  const notes = [
    ['夜间阅读的亮度偏好','把阅读区的亮度和导航区分开调节，保留柔和的纸张色。','每次进入阅读模式时，先沿用上一次选择的字号。'],
    ['星图的坐标换算','图上的距离以视图中心为原点。缩放时保留指针下的坐标。','缩放到 150% 后，北侧的观测点仍应落在原来的指针位置。'],
    ['植物观察记录模板','每周用相同角度记录幼苗的高度、朝向与叶片数量。','生长周期按当地日出计算，一次记录包括一张草图和一段描述。'],
    ['音频素材命名约定','按采集季节、地点别名和声音类型对录音分类。','只记录环境音，避免收录附近的谈话。'],
    ['离线索引的更新顺序','先验证新索引，再切换阅读入口，保留上一版供核对。','离线重启后，未完成的索引不应成为默认版本。'],
    ['导航与快捷键清单','键盘和鼠标两种操作都要能完成定位、阅读和关闭。','每次关闭详情时，把焦点送回最初的条目。'],
    ['展品标签的排版规则','中文名称放在第一行，年代与类别用次要字色显示。','名称过长时保留两行，完整文本在详情页中展示。'],
    ['移动端布局检查','窄窗口折叠侧栏，筛选项允许换行，主内容保留完整宽度。','用 390 像素宽的窗口完成一次不依赖悬停的浏览。'],
    ['记录变更的原则','每次只记录可复核的变化，标明观察与推测的区别。','如有不确定性，附上下一次需要观察的条件。'],
    ['展示配色备忘','青色表示当前选择，琥珀色提醒有内容需要关注。','色彩之外，保留文字与图形标识。'],
    ['内容归类的优先级','先按用途分组，再用标签补充交叉的主题。','同一段笔记只保留一份正文副本。'],
    ['恢复演练笔记','使用一小组虚构文本，确认原件和恢复副本可以独立阅读。','检查历史版本，同时验证空白行和标点。'],
    ['长文的阅读节奏','长段落在合适的位置分节，每一节用一句话提出问题。','对照阅读时允许切换到保留空白的原文模式。'],
    ['图例与读数','圆点表示独立记录，中心节点表示它们共同的归属。','重叠节点可以先放大，也可以从列表定位。'],
    ['本周回顾提纲','挑选三个具体变化，分别说明原因、结果和未决问题。','从最新记录开始核对，避免重复记入旧结论。'],
    ['背景任务验收要点','操作结束后给出可理解的结果，出错时保留原来的数据。','对每一次未成功的验证给出可以重试的入口。']
  ];
  const entries = [], bodies = new Map();
  const date = Date.now() - 3 * 60000;
  for (let i=0; i < projects.length * notes.length; i++) {
    const [title, summary, detail] = notes[i % notes.length];
    const tool = tools[(i * 3 + Math.floor(i / 6)) % tools.length];
    const project = projects[i % projects.length], id = 'exhibit-' + i;
    const tags = ['阅读','设计','归档','检索','观察','规范'];
    const count = [3,2,1,4,2,1,1,2,3,1,1][i % 11];
    const versions = [];
    const updated = date - 60000 * (i*9 + i*i*3);
    for (let v=0; v<count; v++) {
      const timestamp = new Date(updated - v*86400000*(1+i%4)).toISOString();
      const text = [
        '# '+title, '', summary, '', '## 工作笔记', '',
        '本条记录属于「'+project+'」的第 '+(Math.floor(i/16)+1)+' 轮整理。', '',
        '- '+(v===count-1 && v ? '先用短篇样例验证流程。' : detail),
        '- 保留原始记录，复核通过后再更新展示页。', '',
        '## 下一步', '', v ? '用虚构样例完成第一次检查。' : '把验收结果与前一版逐条比较，确认没有遗漏。',
        '', '> 演示文稿 · 所有项目与内容均为虚构。'
      ].join('\n');
      const version = {id:id+'-'+v,timestamp,event:v===count-1?'added':'updated',size:new TextEncoder().encode(text).length};
      versions.push(version);
      bodies.set(id+' '+version.id,text);
      if (!v) bodies.set(id+' current',text);
    }
    entries.push({id,title:project+' · '+title,summary,tool,project,tags:[tags[i%6],tags[(i+1)%6]],
      size:versions[0].size,updatedAt:versions[0].timestamp,category:['记忆','规则','笔记','参考'][i%4],versions});
  }
  return {
    data:{ok:true,entries,versionCount:entries.reduce((n,e)=>n+e.versions.length,0),updatedAt:new Date(date).toISOString()},
    read:key=>({ok:true,body:bodies.get(key),encoding:'utf-8'}),
    search:q=>({ids:entries.filter(e=>bodies.get(e.id+' current').toLowerCase().includes(q.toLowerCase())).map(e=>e.id),skipped:0}),
  };
}
