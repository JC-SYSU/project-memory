import SwiftUI
import AppKit

private func compactDate(_ epoch:Double,calendar:Calendar = .current,asOf:Date = Date()) -> String {
    guard epoch>0 else{return "—"}
    let d=Date(timeIntervalSince1970:epoch)
    if calendar.isDate(d,inSameDayAs:asOf) {return d.formatted(date:.omitted,time:.shortened)}
    return d.formatted(.dateTime.month().day())
}
// A row may be materialized many times in either direction. Cache only its
// displayed date, and replace the cache whenever its calendar context changes.
private final class ListDates {
    private let labels=NSCache<NSNumber,NSString>()
    private let calendar=Calendar.current, asOf=Date()
    init(){labels.countLimit=4096}
    func label(_ epoch:Double)->String {
        let key=NSNumber(value:epoch)
        if let label=labels.object(forKey:key){return label as String}
        let label=compactDate(epoch,calendar:calendar,asOf:asOf)
        labels.setObject(label as NSString,forKey:key)
        return label
    }
}
private struct ClientMark:View{
    enum Style {case list(selected:Bool),reader}
    let client:String,style:Style
    @Environment(\.readerTheme) private var theme
    private var size:CGFloat{
        switch style{case .list:return 11;case .reader:return 13}
    }
    private var ink:Color{
        switch style{
        case .reader:return theme.accent
        case .list(let selected):
            // Selected rows reverse foreground/background in both appearances.
            if client=="codex"{return selected ? Palace.adaptive(0xd9daff,0x282864):ThemeColors.blue.accent.color}
            return selected ? Palace.adaptive(0xffdbc8,0x56291a):ThemeColors.orange.accent.color
        }
    }
    var body:some View{
        Image(systemName:client=="codex" ? "chevron.left.forwardslash.chevron.right":"terminal")
            .resizable().scaledToFit().frame(width:size,height:size).foregroundStyle(ink).accessibilityHidden(true)
    }
}
private struct SessionMetadata:View{
    @Environment(\.readerTypeface) private var face
    @Environment(\.readerTheme) private var theme
    let name:String,path:String,session:Session,copy:(String,String)->Void
    private static let size:CGFloat=12
    private static let capMid=NSFont.systemFont(ofSize:size).capHeight/2

    // Align pictograms and dots to the centre of a capital, not the line box
    // (whose descent differs between proportional and monospaced text).
    private var dot:some View{
        Circle().fill(theme.faint).frame(width:2.5,height:2.5)
            .alignmentGuide(.firstTextBaseline){$0.height/2+Self.capMid}
            .accessibilityHidden(true)
    }
    private func icon(_ symbol:String)->some View{
        Image(systemName:symbol).font(.system(size:11,weight:.medium))
            .foregroundStyle(theme.accent).frame(width:12,height:12)
            .alignmentGuide(.firstTextBaseline){$0.height/2+Self.capMid}
            .accessibilityHidden(true)
    }
    private func copyButton<Label:View>(_ kind:String,_ value:String,@ViewBuilder label:()->Label)->some View{
        Button{copy(value,kind)}label:{label().padding(5)}
            .buttonStyle(PalacePlain(radius:5,copyHaptic:true)).allowsWindowActivationEvents()
            .help("复制"+kind+"："+value).accessibilityLabel("复制"+kind).accessibilityValue(value)
    }
    private var project:some View{
        copyButton("项目路径",path){HStack(alignment:.firstTextBaseline,spacing:4){
            icon("folder");Text(name).truncationMode(.middle)
        }}
    }
    private var client:some View{
        HStack(alignment:.firstTextBaseline,spacing:4){
            ClientMark(client:session.client,style:.reader)
                .alignmentGuide(.firstTextBaseline){$0.height/2+Self.capMid}
            Text(session.author)
        }.padding(.horizontal,5).fixedSize()
    }
    private var date:some View{Text(compactDate(session.time)).padding(.horizontal,5).fixedSize()}
    private var shortID:some View{
        let id=session.id
        return copyButton("完整会话 ID",id){
            Text(verbatim:id).monospaced().lineLimit(1).truncationMode(.middle)
        }
    }
    var body:some View{
        HStack(alignment:.firstTextBaseline,spacing:5){
            project;dot;client;dot;date;dot;shortID
        }.font(face.sized(Self.size)).foregroundStyle(theme.faint).lineLimit(1)
    }
}
// Give each incoming header its own paint-only reveal. Replacing it on the
// next selection discards the old animation without delaying the new session.
private struct HeaderReveal:ViewModifier{
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var shown=false
    func body(content:Content)->some View{
        content.animation(.easeOut(duration:0.22)){view in
            view.opacity(shown || reduceMotion ? 1:0.45)
                .offset(y:shown || reduceMotion ? 0:4)
        }.onAppear{shown=true}
    }
}
private struct ToolbarSearch: NSViewRepresentable {
    @Binding var query:String
    let focusRequest:Int
    final class Coordinator:NSObject,NSSearchFieldDelegate {
        var binding:Binding<String>
        var request:Int
        init(_ field:ToolbarSearch){binding=field.$query;request=field.focusRequest}
        func controlTextDidChange(_ note:Notification){
            if let field=note.object as? NSSearchField {binding.wrappedValue=field.stringValue}
        }
    }
    func makeCoordinator()->Coordinator {Coordinator(self)}
    func makeNSView(context:Context)->NSSearchField {
        let field=NSSearchField()
        field.placeholderString="搜索全部会话";field.setAccessibilityLabel("搜索全部会话")
        field.delegate=context.coordinator
        return field
    }
    func updateNSView(_ field:NSSearchField,context:Context){
        if field.stringValue != query {field.stringValue=query}
        if context.coordinator.request != focusRequest{
            context.coordinator.request=focusRequest
            DispatchQueue.main.async{field.window?.makeFirstResponder(field);field.selectText(nil)}
        }
    }
}

private struct ReaderActions{
    var find:(()->Void)?
    var refresh:(()->Void)?,newSession:(()->Void)?,resume:(()->Void)?,pin:(()->Void)?
    var pinLabel="置顶／取消置顶"
}
private extension FocusedValues{
    @Entry var readerActions:ReaderActions?
}
private struct ReaderCommands:Commands{
    @FocusedValue(\.readerActions) private var actions
    var body:some Commands{
        CommandGroup(replacing:.newItem){
            Button("搜索全部会话"){actions?.find?()}.keyboardShortcut("f").disabled(actions?.find==nil)
            Button("刷新会话列表"){actions?.refresh?()}.keyboardShortcut("r").disabled(actions?.refresh==nil)
            Button("新建会话"){actions?.newSession?()}.keyboardShortcut("n").disabled(actions?.newSession==nil)
            Button("继续会话"){actions?.resume?()}.keyboardShortcut(.return,modifiers:.command).disabled(actions?.resume==nil)
            Button(actions?.pinLabel ?? "置顶／取消置顶"){actions?.pin?()}.keyboardShortcut("p").disabled(actions?.pin==nil)
        }
    }
}
struct ReaderWindow: View {
    @Environment(\.readerTypeface) private var face
    @ObservedObject var lib:Library
    @AppStorage("library.hideEmpty") private var hideEmpty=true
    @AppStorage("library.titleMode") private var titleMode=TitleMode.lastUser
    @State private var notesMode=false
    @State private var query=""
    @State private var focusRequest=0
    @State private var jump:MessageHit?
    @State private var jumpSequence=0
    @State private var search=SessionSearch()
    @State private var hits:[MessageHit]=[]
    @State private var answered:String?
    @State private var searchError=false
    private var searching:Bool{query.contains{!$0.isWhitespace}}
    private var searchField:some View{ToolbarSearch(query:$query,focusRequest:focusRequest).frame(width:240)}
    private func excerpt(_ hit:MessageHit,selected:Bool)->AttributedString{
        var text=AttributedString()
        for (part,match) in hit.preview(query){
            var fragment=AttributedString(part)
            if match{
                fragment.inlinePresentationIntent = .stronglyEmphasized
                fragment.backgroundColor=Color.yellow.opacity(selected ? 0.95:0.72)
                fragment.foregroundColor=Color.black
            }
            text+=fragment
        }
        return text
    }
    @MainActor private func updateSearch()async{
        let q=query
        guard searching else{hits=[];answered=nil;searchError=false;return}
        do{
            try await Task.sleep(for:.milliseconds(140))
            let found=try await search.find(q)
            try Task.checkCancellation()
            hits=found;answered=q;searchError=false
        }catch{if !Task.isCancelled{hits=[];answered=q;searchError=true}}
    }
    private var searchResults:some View{
        VStack(alignment:.leading,spacing:0){
            HStack{
                Text("全部项目 · 消息时间 ↓");Spacer()
                if answered==query && !searchError{Text("\(hits.count) 条消息")}
            }.font(face.caption).foregroundStyle(theme.faint).padding(.horizontal,15).padding(.vertical,16)
            if answered != query{placeholder("正在检索…")}
            else if searchError{placeholder("会话快照暂不可读")}
            else if hits.isEmpty{placeholder("没有匹配的消息")}
            else{
                ScrollView{LazyVStack(alignment:.leading,spacing:2){
                    ForEach(hits){hit in
                        let k=hit.id.session
                        if lib.searchRow(k) != nil {
                            let selected=lib.path==k.path && lib.sid==k.id && jump?.id==hit.id
                            Button{
                                notesMode=false
                                if lib.path != k.path{lib.choose(k.path)}
                                jump=hit;jumpSequence+=1;lib.chooseSession(k.id)
                            } label:{
                                VStack(alignment:.leading,spacing:6){
                                    Text(excerpt(hit,selected:selected)).lineLimit(3)
                                    HStack(spacing:4){
                                        ClientMark(client:k.client,style:.list(selected:selected))
                                        Text((hit.mine ? "你":"助手")+" · "+lib.name(for:k.path)).lineLimit(1).truncationMode(.middle)
                                        Spacer(minLength:2);Text(listDates.label(hit.time)).lineLimit(1)
                                    }.font(face.caption).foregroundStyle(selected ? theme.paper.opacity(0.85):theme.faint)
                                }.padding(8).frame(maxWidth:.infinity,alignment:.leading).contentShape(Rectangle())
                            }.buttonStyle(.plain).foregroundStyle(selected ? theme.paper:theme.ink)
                                .background(selected ? theme.accent:.clear,in:RoundedRectangle(cornerRadius:10,style:.continuous))
                                .help(k.path)
                        }
                    }
                }.padding(.horizontal,8)}
            }
        }.frame(maxWidth:.infinity,maxHeight:.infinity,alignment:.topLeading).background{navigationSurface(theme.colors.middle)}
    }
    @StateObject private var titles=PalaceTitles()
    private func name(_ s:Session)->String{s.displayTitle(titleMode,summary:titles.labels[TitleKey(path:lib.path,id:s.id,client:s.client)])}
    private var visibleProjects:[RowSection<Project>]{lib.projectsSections(pins.projects,periods,hideEmpty:hideEmpty && !notesMode)}
    private func repairSelection(){
        if hideEmpty && !notesMode && !lib.hasSessions(lib.path){lib.choose(visibleProjects.first?.items.first?.id ?? "")}
    }
    @Environment(\.openSettings) private var openSettings
    @AppStorage("appearance.liquidGlass") private var glassEnabled=false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.accessibilityReduceTransparency) private var reduceTransparency
    private var usesGlass:Bool{
        if #available(macOS 26,*){return glassEnabled && !reduceTransparency}
        return false
    }
    // Tint the blurred output, not the glass itself: fading the backing exposes sharp window pixels.
    private let glassTintOpacity=0.95
    @ViewBuilder private var windowBackdrop:some View{
        if #available(macOS 26,*),usesGlass{
            Color.clear.glassEffect(.regular,in:.rect)
                .ignoresSafeArea(.container,edges:[.top,.bottom])
                .allowsHitTesting(false).accessibilityHidden(true)
        }
    }
    @ViewBuilder private func navigationSurface(_ color:ThemeColor)->some View{
        color.color.opacity(usesGlass ? glassTintOpacity:1)
    }
    @State private var paint=ThemePaint(colors:.garden)
    private var theme:ThemePaint{reduceMotion ? ThemePaint(colors:destination.colors):paint}
    private var destination:ReaderTheme{
        guard !notesMode else{return .garden}
        return ReaderTheme(client:current?.client)
    }
    @MainActor private func fade(to target:ReaderTheme) async{
        let start=paint,clock=ContinuousClock(),began=clock.now
        while !Task.isCancelled{
            let elapsed=(clock.now-began).components
            let t=min(1,(Double(elapsed.seconds)+Double(elapsed.attoseconds)*1e-18)/0.36)
            if reduceMotion || t>=1{paint=ThemePaint(colors:target.colors);return}
            paint=start.toward(target.colors,t*t*(3-2*t))
            do{try await Task.sleep(for:.milliseconds(16))}catch{return}
        }
    }
    private func selectSession(_ id:String){
        jump=nil;lib.chooseSession(id)
    }
    @State private var launching:LaunchTarget?
    @State private var launchStatus=""
    @State private var handingOff=false
    private func requestLaunch(_ input:LaunchTarget){
        var target=input;if let session=target.session{target.displayName=name(session)}
        guard !handingOff,launching==nil else{return}
        do{
            guard let plan=try LaunchChoices.read().resolved(for:target) else{launching=target;return}
            handingOff=true;launchStatus="正在打开会话…"
            Task{@MainActor in
                defer{handingOff=false}
                do{launchStatus=try await plan.open(project:target.project)}catch{launchStatus=error.localizedDescription}
            }
        }catch{launchStatus=error.localizedDescription}
    }
    @State private var proportions=PaneWidths()
    @StateObject private var pins=ReaderPins()
    @State private var periods=RowPeriods()
    @State private var listDates=ListDates()
    @StateObject private var book=MemoryBook()
    var current:Session? {lib.currentSession}
    private var readerActions:ReaderActions{
        var actions=ReaderActions()
        actions.find={focusRequest+=1}
        #if NATIVE_TRANSCRIPT
        actions.refresh={lib.refreshSessions()}
        #endif
        let path=lib.path
        guard !path.isEmpty,launching==nil,!book.showing else{return actions}
        if !handingOff{actions.newSession={requestLaunch(LaunchTarget(project:path,session:nil))}}
        guard !notesMode else{return actions}
        if let session=current{
            if session.available && !handingOff{actions.resume={requestLaunch(LaunchTarget(project:path,session:session))}}
            actions.pinLabel=pins.sessions[path]?.contains(session.id)==true ? "取消置顶当前会话":"置顶当前会话"
            actions.pin={pins.toggleSession(session.id,in:path)}
        }else if lib.currentProject != nil{
            actions.pinLabel=pins.projects.contains(path) ? "取消置顶当前项目":"置顶当前项目"
            actions.pin={pins.toggleProject(path)}
        }
        return actions
    }
    var body: some View {
        VStack(spacing:0){
            GeometryReader{geometry in
            let w=geometry.size.width
            let (l,edge)=proportions.widths(w)
            HStack(spacing:0){projectPane.frame(width:l);Group{if searching{searchResults}else{indexPane}}.frame(width:edge-l);detailPane.frame(width:w-edge)}
                .overlay(alignment:.leading){PaneDivider(position:l,range:128...(edge-165)){proportions.first=$0/w}.offset(x:l-5)}
                .overlay(alignment:.leading){PaneDivider(position:edge,range:(l+165)...(w-302)){proportions.secondEdge=$0/w}.offset(x:edge-5)}
        }
        HStack(spacing:7){Circle().fill(lib.indexing ? .orange:theme.accent).frame(width:7,height:7)
            Text(launchStatus.isEmpty ? lib.status:launchStatus);Spacer()
            if titleMode == .palace, !titles.status.isEmpty {Text(titles.status)}
            if !launchStatus.isEmpty{Text(lib.status)}
        }.font(face.caption).foregroundStyle(theme.faint).padding(.horizontal,16).frame(height:36).background{navigationSurface(theme.colors.side)}.overlay(alignment:.top){Rectangle().fill(theme.rule).frame(height:1)}
        }.overlay(alignment:.top){Rectangle().fill(theme.rule).frame(height:1).allowsHitTesting(false)}
        .background(alignment:.top){
            GeometryReader{proxy in
                if usesGlass{navigationSurface(theme.colors.side).frame(height:proxy.safeAreaInsets.top)
                    .frame(maxHeight:.infinity,alignment:.top).ignoresSafeArea(.container,edges:.top)}
            }.allowsHitTesting(false).accessibilityHidden(true)
        }
        .containerBackground(for:.window){windowBackdrop}
        .foregroundStyle(theme.ink).tint(theme.accent)
        .toolbarBackground(theme.side,for:.windowToolbar).toolbarBackgroundVisibility(usesGlass ? .hidden:.visible,for:.windowToolbar)
        .toolbar{
            if #available(macOS 26,*) {
                ToolbarItem{searchField}.sharedBackgroundVisibility(.hidden)
                ToolbarItem{newSessionButton}.sharedBackgroundVisibility(.hidden)
                ToolbarItem{settingsButton}.sharedBackgroundVisibility(.hidden)
            }else{ToolbarItem{searchField};ToolbarItem{newSessionButton};ToolbarItem{settingsButton}}
        }
        .onReceive(NotificationCenter.default.publisher(for:.NSCalendarDayChanged)){_ in periods=RowPeriods();listDates=ListDates()}
        .onReceive(NotificationCenter.default.publisher(for:.NSSystemTimeZoneDidChange)){_ in periods=RowPeriods();listDates=ListDates()}
        .onReceive(NotificationCenter.default.publisher(for:NSLocale.currentLocaleDidChangeNotification)){_ in periods=RowPeriods();listDates=ListDates()}
        .sheet(item:$launching){target in LaunchSheet(target:target){launchStatus=$0}.tint(theme.accent).background(theme.paper)}
        .focusedSceneValue(\.readerActions,readerActions)
        .task(id:"\(lib.searchRevision):\(lib.indexing):\(titles.labels.count):\(query)"){await updateSearch()}
        .environment(\.readerTheme,theme)
        .environment(\.readerDestination,destination)
        .task(id:"\(titleMode.rawValue):\(lib.indexing):\(lib.admissionsRevision)"){
            if titleMode == .palace{await titles.refresh(generate:!lib.indexing)}else{titles.status=""}
        }
        .task(id:destination){await fade(to:destination)}
        .frame(minWidth:740,minHeight:430).onAppear{lib.start()}
        .onChange(of:notesMode){_,v in if v {book.open(lib.path)}else{repairSelection()}}
        .onChange(of:hideEmpty){_,_ in repairSelection()}
        .onChange(of:lib.indexing){_,v in if !v{repairSelection()}}
        .onChange(of:lib.path){_,path in book.reset();if notesMode {book.open(path)}}.onReceive(NotificationCenter.default.publisher(for:NSApplication.willTerminateNotification)){ _ in lib.stop() }
    }
    private var newSessionButton:some View{
        Button{requestLaunch(LaunchTarget(project:lib.path,session:nil))} label:{Label("新建会话",systemImage:"plus").labelStyle(.iconOnly)}
            .buttonStyle(PalaceAction()).accessibilityLabel("新建会话").help("在当前项目中新建会话").disabled(lib.path.isEmpty || handingOff)
    }
    private var settingsButton:some View{
        Button{openSettings()} label:{Label("设置",systemImage:"gearshape").labelStyle(.iconOnly)}
            .buttonStyle(PalaceAction()).accessibilityLabel("设置").help("设置")
    }
    private func copy(_ value:String,_ kind:String){launchStatus=copyValue(value) ? "已复制"+kind:"未能写入剪贴板"}
    private var projectPane:some View{
        VStack(alignment:.leading,spacing:0){
            caption("LIBRARY","项目文件夹")
            PalaceRows(sections:visibleProjects,selected:lib.path,choose:{path in lib.choose(path)},rowSpacing:2,commands:{p in [
                RowCommand(label:"新建会话",hoverIcon:"plus",disabled:handingOff){requestLaunch(LaunchTarget(project:p.id,session:nil))},
                RowCommand(label:"复制项目路径"){copy(p.id,"项目路径")}
            ]},togglePin:{pins.toggleProject($0.id)}){p in
                HStack(alignment:.center,spacing:7){
                    ProjectFolderIcon(path:p.id,size:18)
                    VStack(alignment:.leading,spacing:3){
                        Text(lib.name(for:p)).lineLimit(1)
                        if lib.duplicateNames.contains(lib.name(for:p)){Text(URL(fileURLWithPath:p.id).deletingLastPathComponent().path).font(face.caption2).foregroundStyle(p.id==lib.path ? theme.paper.opacity(0.85):theme.faint).lineLimit(1).truncationMode(.middle)}
                        Text(listDates.label(p.latest)).font(face.caption).foregroundStyle(p.id==lib.path ? theme.paper.opacity(0.85):theme.faint)
                    }.opacity(p.id==lib.path ? 1:0.8)
                }.help(p.id)
            }
        }.frame(maxWidth:.infinity,maxHeight:.infinity,alignment:.topLeading).background{navigationSurface(theme.colors.side)}
    }
    private var indexPane:some View{
        VStack(alignment:.leading,spacing:0){
            HStack(spacing:2){ForEach([false,true],id:\.self){mode in
                Button{notesMode=mode} label:{Text(mode ? "记忆":"会话").frame(maxWidth:.infinity).padding(.vertical,4)
                    .foregroundStyle(notesMode==mode ? theme.accent:theme.ink)
                    .background(notesMode==mode ? theme.paper:.clear,in:RoundedRectangle(cornerRadius:9,style:.continuous))
                    .shadow(color:notesMode==mode ? .black.opacity(0.09):.clear,radius:1,y:1)}
                    .buttonStyle(PalacePlain()).accessibilityAddTraits(notesMode==mode ? .isSelected:[])
            }}.padding(3).background(theme.side,in:RoundedRectangle(cornerRadius:11,style:.continuous))
                .padding(.horizontal,9).padding(.top,18).padding(.bottom,16)
            Text(notesMode ? "最近入库 ↓":"最近活跃 ↓").font(face.caption).foregroundStyle(theme.faint).padding(.leading,17).padding(.bottom,12)
            if notesMode {MemoryList(book:book)}
            else if lib.sessions.isEmpty {placeholder(lib.indexing ? "正在索引会话…" : "此项目没有会话")}
            else{
                PalaceRows(sections:lib.sessionsSections(pins.sessions[lib.path] ?? [],periods),selected:lib.sid,choose:selectSession,commands:{s in [
                    RowCommand(label:"继续会话",hoverIcon:"arrow.turn.up.right",disabled:!s.available || handingOff){requestLaunch(LaunchTarget(project:lib.path,session:s))},
                    RowCommand(label:"复制会话 ID"){copy(s.id,"完整会话 ID")},
                    RowCommand(label:"复制项目路径"){copy(lib.path,"项目路径")}
                ]},
                    togglePin:{pins.toggleSession($0.id,in:lib.path)}){s in
                    VStack(alignment:.leading,spacing:6){
                        Text(name(s)).lineLimit(2)
                        HStack(spacing:4){
                            Text(listDates.label(s.time)+" ·")
                            ClientMark(client:s.client,style:.list(selected:s.id==lib.sid))
                            Text(s.author)
                        }.lineLimit(1).font(face.caption).foregroundStyle(s.id==lib.sid ? theme.paper.opacity(0.85):theme.faint)
                    }.opacity(s.id==lib.sid ? 1:0.8)
                }
            }
        }.frame(maxWidth:.infinity,maxHeight:.infinity,alignment:.topLeading).background{navigationSurface(theme.colors.middle)}
    }
    private var detailPane:some View{
            VStack(alignment:.leading,spacing:0){
                if notesMode {MemoryDetail(book:book,project:lib.path,name:lib.name(for:lib.path)){launchStatus=$0}} else if let s=current {
                    VStack(alignment:.leading,spacing:8){
                        Text("SESSION TRANSCRIPT").font(.caption.monospaced().weight(.semibold)).tracking(2).foregroundStyle(theme.accent)
                        Text(name(s)).font(.custom("Songti SC",size:28).weight(.semibold)).lineLimit(2)
                        SessionMetadata(name:lib.name(for:lib.path),path:lib.path,session:s,copy:copy)
                    }.modifier(HeaderReveal()).id(s.id).padding(.top,24).padding(.bottom,14)
                    Divider().padding(.bottom,16)
                    if lib.reading.isEmpty {
                        // Older pages keep the same today/date labels as the first paint, even past midnight.
                        let messages=lib.messages, calendar=Calendar.current, asOf=Date()
                        let ordinal=jump.flatMap{hit -> Int? in
                            guard hit.id.session.path==lib.path,hit.id.session.id==s.id else{return nil}
                            let i=hit.id.ordinal
                            if messages.indices.contains(i),messages[i].body==hit.body{return i}
                            return messages.firstIndex{$0.body==hit.body && $0.user==hit.mine}
                        }
                        MarkdownPane(key:s.id+"@"+String(lib.transcriptRevision)+"#"+String(jumpSequence),anchor:ordinal,transcript:TranscriptPages(count:messages.count){range in messages[range].map{
                            MarkdownEntry(body:$0.body,label:($0.user ? "你":s.author)+"　"+compactDate($0.time,calendar:calendar,asOf:asOf),mine:$0.user)
                        }})
                    } else {placeholder(lib.reading)}
                    Button {requestLaunch(LaunchTarget(project:lib.path,session:s))} label:{
                        Text("继续会话").font(face.headline).frame(maxWidth:.infinity).padding(.vertical,11)
                            .foregroundStyle(theme.paper).background(theme.accent,in:RoundedRectangle(cornerRadius:14,style:.continuous))
                    }.buttonStyle(PalacePlain(radius:14,primary:true)).disabled(!s.available || handingOff).padding(.vertical,15)
                } else if let project=lib.currentProject{
                    ProjectDossier(lib:lib,project:project){launchStatus=$0}.id(project.id)
                } else {placeholder(lib.projects.isEmpty ? (lib.indexing ? "正在发现项目和会话…" : "未发现可读取的项目"):"选择一个会话")}
            }.padding(.horizontal,26).frame(maxWidth:.infinity,maxHeight:.infinity,alignment:.topLeading).background(theme.paper,ignoresSafeAreaEdges:[])
    }
    func caption(_ label:String,_ name:String)->some View {
        VStack(alignment:.leading,spacing:3){Text(label).font(.caption2.monospaced().bold()).tracking(2).foregroundStyle(theme.accent);Text(name).font(face.headline)}.padding(.horizontal,17).padding(.top,18).padding(.bottom,15)
    }
    func placeholder(_ text:String)->some View {Text(text).font(face.callout).foregroundStyle(.secondary).frame(maxWidth:.infinity,maxHeight:.infinity)}
}
class AppDelegate:NSObject,NSApplicationDelegate {
    var reopen:(()->Void)?
    func applicationShouldHandleReopen(_ sender:NSApplication,hasVisibleWindows:Bool)->Bool {
        if !hasVisibleWindows,let reopen{reopen();return false}
        return true
    }
    func applicationShouldTerminateAfterLastWindowClosed(_ sender:NSApplication)->Bool {false}
}
@main struct PalaceApp:App {
    @Environment(\.openWindow) private var openWindow
    private let theme=ThemePaint(colors:.garden)
    @NSApplicationDelegateAdaptor(AppDelegate.self) var delegate
    @StateObject var library=Library()
    @AppStorage("confirmedAppDiskAccess") var confirmed=false
    var body:some Scene {Window("淘记记",id:"reader"){
        Group { if confirmed {ReaderWindow(lib:library)} else {
            VStack(alignment:.leading,spacing:16){
                Image(systemName:"externaldrive.badge.checkmark").font(.largeTitle).foregroundStyle(theme.accent)
                Text("先授权，再发现项目").modifier(WelcomeTitle())
                Text("在「系统设置 → 隐私与安全性 → 完全磁盘访问权限」中，仅添加并启用淘记记 App。无需授权 Python 或终端。")
                Text("请按系统提示退出并重新打开 App，再开始扫描。确认之前不会扫描文件；此按钮不会代你授予权限。").foregroundStyle(.secondary)
                HStack{
                    Button("打开完全磁盘访问设置"){NSWorkspace.shared.open(URL(string:"x-apple.systempreferences:com.apple.preference.security?Privacy_AllFiles")!)}
                    Button("在访达中显示此 App"){NSWorkspace.shared.activateFileViewerSelecting([Bundle.main.bundleURL])}
                }
                Divider()
                Button("已在系统中启用，开始扫描"){confirmed=true}.buttonStyle(PalaceAction(tone:.primary))
            }.buttonStyle(PalaceAction(tone:.outline)).foregroundStyle(theme.ink).frame(maxWidth:500,alignment:.leading).padding(35).frame(minWidth:660,minHeight:410).frame(maxWidth:.infinity,maxHeight:.infinity).background(theme.paper)
            .overlay(alignment:.top){Rectangle().fill(theme.rule).frame(height:1).allowsHitTesting(false)}
        }
        }.modifier(ReaderTypography()).onAppear{delegate.reopen={openWindow(id:"reader")}}
    }.windowToolbarStyle(.unifiedCompact).defaultSize(width:1050,height:670)
    .commands{ReaderCommands()}
    Settings { LaunchPreferences().modifier(ReaderTypography()).navigationTitle("淘记记设置") }
    }
}
private struct WelcomeTitle:ViewModifier{
    @Environment(\.readerTypeface) var face
    func body(content:Content)->some View{content.font(face.title.bold())}
}
