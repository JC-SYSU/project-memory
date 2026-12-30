import AppKit
import SwiftUI

enum Harness:String, CaseIterable, Identifiable {
    case claude="Claude Code", codex="Codex"
    var id:Self{self}

}
enum TerminalChoice:String, CaseIterable, Identifiable{
    case system="系统终端", ghost="Ghostty"
    var id:Self{self}
    var bundle:String{self == .system ? "com.apple.Terminal":"com.mitchellh.ghostty"}
}
enum ContinueChoice:String, CaseIterable, Identifiable{
    case fork="基于旧会话新建", resume="直接恢复旧会话"
    var id:Self{self}
}
struct LaunchError:LocalizedError{
    var errorDescription:String?
    init(_ message:String){errorDescription=message}
}
struct LaunchTarget:Identifiable{
    let id=UUID()
    let project:String
    let session:Session?
    var displayName:String?
    init(project:String,session:Session?){self.project=project;self.session=session}
    var name:String{URL(fileURLWithPath:project).lastPathComponent}
    var original:Harness?{
        switch session?.client{case "codex":return .codex;case "claude-code":return .claude;default:return nil}
    }
    func plan(_ selected:Harness,_ mode:ContinueChoice,_ terminal:TerminalChoice?)throws->LaunchPlan?{
        var client=selected
        var resumeID:String?,prompt:String?
        if let s=session{
            guard s.available else{throw LaunchError("原会话不可读，无法继续。")}
            guard UUID(uuidString:s.id) != nil else{throw LaunchError("该会话没有可用于启动客户端的完整 ID。")}
            if mode == .resume{
                guard let original else{throw LaunchError("无法识别原客户端，不能直接恢复。")}
                client=original;resumeID=s.id
            }else{
                prompt=(client == .codex ? "$continue-session ":"请使用 continue-session 技能读取并接续旧会话：")+s.id
            }
        }
        if client == .codex{
            var link=URLComponents()
            link.scheme="codex";link.host="threads";link.path="/"+(resumeID ?? "new")
            if resumeID==nil{
                var items=[URLQueryItem(name:"path",value:project)]
                if let prompt{items.append(URLQueryItem(name:"prompt",value:prompt))}
                link.queryItems=items
                // Desktop uses URLSearchParams, which decodes a literal plus as a space.
                link.percentEncodedQuery=link.percentEncodedQuery?.replacingOccurrences(of:"+",with:"%2B")
            }
            guard let url=link.url else{throw LaunchError("无法生成 Codex 桌面端会话链接。")}
            return .codex(url)
        }
        guard let terminal else{return nil}
        return .claude(terminal,resumeID.map{["--resume",$0]} ?? prompt.map{[$0]} ?? [])
    }
}
// nil is “询问”. Asking is a preference, never an executable or a terminal.
struct LaunchChoices {
    var client:Harness?,continueClient:Harness?,mode:ContinueChoice?,terminal:TerminalChoice?
    static func read(_ d:UserDefaults = .standard)->Self{
        Self(client:d.string(forKey:"launch.client").flatMap(Harness.init(rawValue:)),
             continueClient:d.string(forKey:"launch.continueClient").flatMap(Harness.init(rawValue:)),
             mode:d.string(forKey:"launch.mode").flatMap(ContinueChoice.init(rawValue:)),
             terminal:d.string(forKey:"launch.terminal").flatMap(TerminalChoice.init(rawValue:)))
    }
    func resolved(for target:LaunchTarget)throws->LaunchPlan?{
        let behavior:ContinueChoice
        if target.session==nil{behavior = .fork}
        else if let mode{behavior=mode}else{return nil}
        let harness:Harness
        if behavior == .resume{
            guard let original=target.original else{throw LaunchError("无法识别原客户端，不能直接恢复。")};harness=original
        }else if let choice=(target.session==nil ? client:continueClient){harness=choice}else{return nil}
        return try target.plan(harness,behavior,terminal)
    }
}
enum LaunchPlan:Equatable{
    case codex(URL), claude(TerminalChoice,[String])
    @MainActor func open(project:String)async throws->String{
        let fm=FileManager.default
        var isDir:ObjCBool=false
        guard project.hasPrefix("/"),fm.fileExists(atPath:project,isDirectory:&isDir),isDir.boolValue else{throw LaunchError("项目目录不存在；没有启动会话。")}
        switch self{
        case let .codex(link):
            guard let app=NSWorkspace.shared.urlForApplication(withBundleIdentifier:"com.openai.codex") else{throw LaunchError("未找到 Codex 桌面 App。请安装后重试。")}
            let config=NSWorkspace.OpenConfiguration();config.activates=true
            _=try await NSWorkspace.shared.open([link],withApplicationAt:app,configuration:config)
            return "已将会话请求交给 Codex 桌面端"
        case let .claude(terminal,args):
            let home=fm.homeDirectoryForCurrentUser.path
            let paths=[home+"/.local/bin/claude","/opt/homebrew/bin/claude","/usr/local/bin/claude"]
            guard let executable=paths.first(where:fm.isExecutableFile(atPath:)) else{throw LaunchError("找不到 Claude Code 可执行文件。请先安装该客户端，再重试。")}
            try await TerminalHandoff.run(project:project,executable:executable,args:args,terminal:terminal)
            return "已在"+terminal.rawValue+"启动 Claude Code"
        }
    }
}
struct LaunchPreferences:View{
    @Environment(\.readerTypeface) private var face
    @Environment(\.readerTheme) private var theme
    @Environment(\.dismiss) private var dismiss
    @State private var hideEmpty=(UserDefaults.standard.object(forKey:"library.hideEmpty") as? Bool) ?? true
    @State private var titleMode=TitleMode(rawValue:UserDefaults.standard.string(forKey:"library.titleMode") ?? "") ?? .lastUser
    @State private var glass=UserDefaults.standard.bool(forKey:"appearance.liquidGlass")
    @State private var cite=UserDefaults.standard.bool(forKey:MessageOrigin.preference)
    @State private var family=UserDefaults.standard.string(forKey:"appearance.fontFamily") ?? ""
    private static let families=NSFontManager.shared.availableFontFamilies.filter{!$0.hasPrefix(".")}
        .sorted{$0.localizedStandardCompare($1) == .orderedAscending}
    @State private var draft=LaunchChoices.read()
    private func choice<T:Hashable>(_ label:String,_ values:[T],_ selection:Binding<T>,name:@escaping(T)->String)->some View{
        HStack{Text(label);Spacer()
            Menu{ForEach(values,id:\.self){v in Button{selection.wrappedValue=v}label:{
                if v==selection.wrappedValue{Label(name(v),systemImage:"checkmark")}else{Text(name(v))}
            }}}label:{HStack{Text(name(selection.wrappedValue));Image(systemName:"chevron.down").font(face.caption2).accessibilityHidden(true)}
                .padding(.horizontal,9).padding(.vertical,5)
                .background(theme.side,in:RoundedRectangle(cornerRadius:9,style:.continuous))
                .overlay{RoundedRectangle(cornerRadius:9,style:.continuous).strokeBorder(theme.rule)}}
                .menuStyle(.button).buttonStyle(.plain).menuIndicator(.hidden).fixedSize().pointerPaint(9).accessibilityLabel(label+"："+name(selection.wrappedValue))
        }
    }
    var body:some View{VStack(alignment:.leading,spacing:14){
        Text("外观").font(face.headline)
        if #available(macOS 26,*) {
            Text("系统开启「减少透明度」时，液态玻璃仍使用实色。").font(face.caption).foregroundStyle(theme.faint)
            choice("液态玻璃",[false,true],$glass){$0 ? "开启":"关闭"}
        } else {
            Text("液态玻璃需要 macOS 26 或更高版本。").font(face.caption).foregroundStyle(theme.faint)
        }
        choice("界面字体",["",ReaderTypeface.systemMono]+Self.families,$family){
            switch $0 {
            case "": "系统默认"
            case ReaderTypeface.systemMono: "系统等宽"
            default: $0
            }
        }
        Divider()
        choice("会话页隐藏无会话项目",[false,true],$hideEmpty){$0 ? "开启":"关闭"}
        choice("复制消息时附加引用头",[false,true],$cite){$0 ? "开启":"关闭"}
            .onAppear{cite=UserDefaults.standard.bool(forKey:MessageOrigin.preference)}
        Text("开启后，复制的 Markdown 会包含角色、客户端、会话 ID 和完整项目路径。导出文件不受影响。").font(face.caption).foregroundStyle(theme.faint)
        choice("会话名称",TitleMode.allCases,$titleMode){$0.rawValue}
        if titleMode == .palace {
            Text("保存后，新收录会话的可见正文将发送给记忆抽取 API 生成概括，可能产生费用。不补发历史会话；没有概括时显示首条消息。").font(face.caption).foregroundStyle(theme.faint)
        }
        Divider()
        Text("启动偏好").font(face.headline)
        Text("选「询问」时才弹窗；已指定的选项直接使用。").font(face.caption).foregroundStyle(theme.faint)
        choice("默认新建客户端",[nil]+Harness.allCases.map(Optional.some),$draft.client){$0?.rawValue ?? "询问"}
        choice("默认继续方式",[nil]+ContinueChoice.allCases.map(Optional.some),$draft.mode){$0?.rawValue ?? "询问"}
        if draft.mode == .fork{
            choice("默认继续客户端",[nil]+Harness.allCases.map(Optional.some),$draft.continueClient){$0?.rawValue ?? "询问"}
        }
        choice("Claude Code 默认终端",[nil]+TerminalChoice.allCases.map(Optional.some),$draft.terminal){$0?.rawValue ?? "询问"}
        HStack{Spacer();Button("取消"){dismiss()}.buttonStyle(PalaceAction()).keyboardShortcut(.cancelAction)
            Button("保存"){
                UserDefaults.standard.set(cite,forKey:MessageOrigin.preference)
                let d=UserDefaults.standard;d.set(hideEmpty,forKey:"library.hideEmpty");d.set(titleMode.rawValue,forKey:"library.titleMode");d.set(draft.client?.rawValue ?? "询问",forKey:"launch.client");d.set(draft.continueClient?.rawValue ?? "询问",forKey:"launch.continueClient");d.set(draft.mode?.rawValue ?? "询问",forKey:"launch.mode");d.set(draft.terminal?.rawValue ?? "询问",forKey:"launch.terminal");d.set(glass,forKey:"appearance.liquidGlass");d.set(family,forKey:"appearance.fontFamily");dismiss()
            }.buttonStyle(PalaceAction(tone:.primary)).keyboardShortcut(.defaultAction)
        }.padding(.top,6)
    }.padding(24).frame(width:430).foregroundStyle(theme.ink).background(theme.paper).onAppear{hideEmpty=(UserDefaults.standard.object(forKey:"library.hideEmpty") as? Bool) ?? true;titleMode=TitleMode(rawValue:UserDefaults.standard.string(forKey:"library.titleMode") ?? "") ?? .lastUser;draft=LaunchChoices.read();glass=UserDefaults.standard.bool(forKey:"appearance.liquidGlass");family=UserDefaults.standard.string(forKey:"appearance.fontFamily") ?? ""}}
}
@MainActor enum TerminalHandoff {
    static func quoted(_ s:String)->String {"'"+s.replacingOccurrences(of:"'",with:"'\\''")+"'"}
    static func run(project:String,executable:String,args:[String],terminal:TerminalChoice) async throws{
        let fm=FileManager.default
        guard let app=NSWorkspace.shared.urlForApplication(withBundleIdentifier:terminal.bundle) else{throw LaunchError("未找到"+terminal.rawValue+"。请在设置中手动选择其他终端。")}
        let helper=Bundle.main.bundleURL.appendingPathComponent("Contents/Helpers/SessionHandoff")
        guard fm.isExecutableFile(atPath:helper.path) else{throw LaunchError("App 缺少启动组件。")}
        let dir=fm.temporaryDirectory.appendingPathComponent("mp-open-"+UUID().uuidString,isDirectory:true)
        try fm.createDirectory(at:dir,withIntermediateDirectories:false,attributes:[.posixPermissions:0o700])
        let script=dir.appendingPathComponent("启动.command")
        let receipt=dir.appendingPathComponent("receipt")
        defer {
            // Only this request's files. An already claimed launch may finish its
            // receipt after timeout; never retry or signal the user's client.
            for f in [script,receipt,dir.appendingPathComponent("receipt.pending")] {try? fm.removeItem(at:f)}
            _=rmdir(dir.path)
        }
        let cmd=([helper.path,script.path,project,executable]+args).map(quoted).joined(separator:" ")
        let body="#!/bin/sh\ncd "+quoted(dir.path)+" || exit 1\nexec "+cmd+"\n"
        try Data(body.utf8).write(to:script,options:.withoutOverwriting)
        try fm.setAttributes([.posixPermissions:0o700],ofItemAtPath:script.path)
        let c=NSWorkspace.OpenConfiguration();c.activates=true
        if terminal == .ghost {
            c.createsNewApplicationInstance=true
            c.arguments=["--window-save-state=never","--initial-window=true","-e","/bin/sh",script.path]
            _=try await NSWorkspace.shared.openApplication(at:app,configuration:c)
        }else{
            _=try await NSWorkspace.shared.open([script],withApplicationAt:app,configuration:c)
        }
        for _ in 0..<150{
            if let data=try? String(contentsOf:receipt,encoding:.utf8),let rc=Int32(data.trimmingCharacters(in:.whitespacesAndNewlines)){
                guard rc==0 else{throw LaunchError("客户端未能启动："+String(cString:strerror(rc)))}
                return
            }
            try await Task.sleep(nanoseconds:100_000_000)
        }
        throw LaunchError("未收到客户端启动回执。请先查看"+terminal.rawValue+"窗口；没有自动重试。")
    }
}
struct LaunchSheet:View{
    @Environment(\.readerTypeface) private var face
    @Environment(\.readerTheme) private var theme
    let target:LaunchTarget
    let completed:(String)->Void
    @Environment(\.dismiss) private var dismiss
    private let defaults:LaunchChoices
    @State private var picks:LaunchChoices
    @State private var busy=false
    @State private var problem=""
    init(target:LaunchTarget,completed:@escaping(String)->Void){
        self.target=target;self.completed=completed
        var d=LaunchChoices.read()
        // A hidden fork preference is dormant when the user asks to choose the mode each time.
        if d.mode != .fork{d.continueClient=nil}
        defaults=d;_picks=State(initialValue:d)
    }
    var resuming:Bool{target.session != nil && picks.mode == .resume}
    var needsClient:Bool{target.session==nil ? defaults.client==nil : picks.mode == .fork && defaults.continueClient==nil}
    var effectiveClient:Harness?{resuming ? target.original:(target.session==nil ? picks.client:picks.continueClient)}
    var ready:Bool{(effectiveClient != .claude || picks.terminal != nil) && (target.session==nil || picks.mode != nil) && (resuming || effectiveClient != nil)}
    var body:some View{
        VStack(alignment:.leading,spacing:16){
            Text(target.session==nil ? "新建会话":"如何继续这段会话？").font(face.headline)
            Text(target.name+"　/　"+(target.displayName ?? target.session?.title ?? "在此项目中启动"))
                .font(face.caption).foregroundStyle(theme.faint).lineLimit(2).help(target.project)
            if target.session != nil && defaults.mode==nil{
                HStack(spacing:10){ForEach(ContinueChoice.allCases){item in
                    Button(item == .fork ? "基于旧会话新建":"恢复原会话"){picks.mode=item}
                        .buttonStyle(PalaceTile(selected:picks.mode==item)).accessibilityAddTraits(picks.mode==item ? .isSelected:[])
                }}
                Text(picks.mode==nil ? "请选择继续方式。":resuming ? "恢复原会话，沿用原客户端与 ID。":"读取旧对话，在所选客户端中开启独立会话。")
                    .font(face.callout).foregroundStyle(theme.faint)
            }
            if needsClient {
                HStack(spacing:10){ForEach(Harness.allCases){item in
                    Button{if target.session==nil{picks.client=item}else{picks.continueClient=item}} label:{
                        VStack(spacing:5){Image(nsImage:NSImage(contentsOf:Bundle.main.url(forResource:item == .claude ? "Claude":"ChatGPT",withExtension:"jpg",subdirectory:"ClientIcons")!)!)
                            .resizable().scaledToFit().frame(width:36,height:36)
                            .clipShape(RoundedRectangle(cornerRadius:8,style:.continuous)).accessibilityHidden(true)
                            Text(item.rawValue)}
                    }.buttonStyle(PalaceTile(selected:effectiveClient==item)).accessibilityAddTraits(effectiveClient==item ? .isSelected:[])
                }}
            }
            if effectiveClient == .claude && defaults.terminal==nil{
                Text("打开终端").font(face.caption).foregroundStyle(theme.faint)
                HStack(spacing:10){ForEach(TerminalChoice.allCases){item in
                    Button(item.rawValue){picks.terminal=item}.buttonStyle(PalaceTile(selected:picks.terminal==item))
                        .accessibilityAddTraits(picks.terminal==item ? .isSelected:[])
                }}
            }
            if !problem.isEmpty{Text(problem).foregroundStyle(.red).textSelection(.enabled)}
            HStack{if effectiveClient == .codex{Label("Codex 桌面端",systemImage:"macwindow").foregroundStyle(.secondary)}else if effectiveClient == .claude,let t=defaults.terminal{Label(t.rawValue,systemImage:"macwindow").foregroundStyle(.secondary)};Spacer()
                Button("取消"){dismiss()}.buttonStyle(PalaceAction()).keyboardShortcut(.cancelAction)
                Button(busy ? "等待回执…":"打开会话 ↗"){launch()}.buttonStyle(PalaceAction(tone:.primary)).keyboardShortcut(.defaultAction).disabled(!ready)
            }
        }.padding(24).frame(width:430).foregroundStyle(theme.ink).presentationBackground(theme.paper).disabled(busy).interactiveDismissDisabled(busy)
    }
    func launch(){
        guard !busy else{return};busy=true;problem=""
        Task{@MainActor in
            do{
                guard let plan=try picks.resolved(for:target) else{throw LaunchError("请补全询问项。")}
                completed(try await plan.open(project:target.project));dismiss()
            }catch{problem=error.localizedDescription;busy=false}
        }
    }
}
