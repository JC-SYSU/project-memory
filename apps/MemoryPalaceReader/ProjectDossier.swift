import AppKit
import SwiftUI

private actor ProjectIcons {
    static let shared=ProjectIcons()
    private let cache=NSCache<NSString,NSImage>()
    private init(){cache.countLimit=512}
    func icon(for path:String)->NSImage? {
        guard !Task.isCancelled else{return nil}
        if let image=cache.object(forKey:path as NSString){return image}
        let image=NSWorkspace.shared.icon(forFile:path)
        cache.setObject(image,forKey:path as NSString)
        return image
    }
}
struct ProjectFolderIcon:View{
    let path:String,size:CGFloat
    @State private var icon:NSImage?
    var body:some View{
        Group{if let icon{Image(nsImage:icon).resizable().scaledToFit()}else{Color.clear}}
            .frame(width:size,height:size).accessibilityHidden(true)
            .task(id:path){
                let image=await ProjectIcons.shared.icon(for:path)
                if !Task.isCancelled{icon=image}
            }
    }
}
struct ProjectDossier:View{
    @Environment(\.readerTypeface) private var face
    @Environment(\.readerTheme) private var theme
    @ObservedObject var lib:Library
    let project:Project,report:(String)->Void
    @State private var hover=false
    @State private var editing=false
    @State private var draft=""
    @State private var titleLimit:CGFloat=0
    @FocusState private var field:Bool
    private func save(){lib.setAlias(draft,for:project);editing=false}
    private var projectTitle:some View{
        let name=editing ? draft:lib.name(for:project)
        let font=Font.custom("Songti SC",size:28).weight(.semibold)
        // The text sets the group's width. A flexible TextField as the layout
        // root would push the pencil to the edge of the entire reading pane.
        return Text(verbatim:name.isEmpty ? "项目名称":name)
            .font(font).foregroundStyle(theme.ink).multilineTextAlignment(.center)
            .fixedSize(horizontal:false,vertical:true).padding(.horizontal,2).padding(.vertical,2)
            .opacity(editing ? 0:1).accessibilityHidden(editing)
            .overlay{if editing{
                TextField("项目名称",text:$draft,axis:.vertical)
                    .textFieldStyle(.plain).font(font).foregroundStyle(theme.ink)
                    .multilineTextAlignment(.center).focused($field).accessibilityLabel("项目别名")
                    // Keep native line wrapping stable when a paste grows the title in one event.
                    .frame(width:titleLimit > 0 ? titleLimit:nil)
                    .frame(maxWidth:.infinity).clipped().contentShape(Rectangle())
            }}
            .onKeyPress(.return){
                guard editing,(NSApp.keyWindow?.firstResponder as? NSTextView)?.hasMarkedText() != true else{return .ignored}
                save();return .handled
            }
            .onExitCommand{if editing{editing=false}}
            .padding(.horizontal,32)
            .overlay(alignment:.trailing){
                if editing{
                    titleAction("保存别名","checkmark",save)
                }else{
                    titleAction("编辑项目别名","pencil",visible:hover){draft=lib.name(for:project);editing=true}
                }
            }
            .overlay(alignment:.leading){if editing{titleAction("取消编辑","xmark"){editing=false}}}
            .onHover{over in
                hover=over
            }
            .onChange(of:editing){_,active in field=active}
    }
    private func titleAction(_ label:String,_ symbol:String,visible:Bool=true,_ action:@escaping()->Void)->some View{
        Button(action:action){Image(systemName:symbol).font(.system(size:13,weight:.medium))
            .foregroundStyle(theme.accent).opacity(visible ? 1:0).frame(width:28,height:28)}
            .buttonStyle(PalacePlain(radius:8)).accessibilityLabel(label).help(label)
    }
    private func metric(_ label:String,_ value:String,emphasis:Bool=false)->some View{
        HStack(alignment:.firstTextBaseline,spacing:10){
            Text(label).foregroundStyle(theme.faint);Spacer()
            Text(value).font(emphasis ? .system(size:20,weight:.medium,design:.serif):face.body)
                .monospacedDigit().foregroundStyle(emphasis ? theme.accent:theme.ink).multilineTextAlignment(.trailing)
        }.padding(.vertical,6)
    }
    var body:some View{
        ScrollView{
            VStack(alignment:.leading,spacing:12){
                Text("PROJECT DOSSIER　/　项目档案").font(.caption.monospaced().weight(.semibold)).tracking(1.6).foregroundStyle(theme.accent)
                VStack(spacing:6){
                    ProjectFolderIcon(path:project.id,size:88)
                    projectTitle
                    CopyChip(title:project.id,value:project.id,kind:"项目路径",mono:true,report:report)
                }.frame(maxWidth:.infinity)
                .onGeometryChange(for:CGFloat.self){max(0,$0.size.width-64)} action:{titleLimit=$0}
                .padding(.vertical,8)
                Divider()
                VStack(spacing:2){
                    metric("收录会话","\(lib.sessions.count) 场",emphasis:true)
                    metric("记忆数量","\(project.memories) 条",emphasis:true)
                    let time=lib.sessions.first?.time ?? 0
                    metric("上一次互动",time>0 ? Date(timeIntervalSince1970:time).formatted(date:.abbreviated,time:.shortened):lib.indexing ? "正在索引…" : lib.sessions.isEmpty ? "尚无互动":"时间未知")
                    let source=lib.sessionSources
                    metric("会话来源",source.isEmpty ? "—":source)
                }
                Divider()
                Text(lib.indexing ? "正在索引，会话统计将随结果更新。":lib.sessions.isEmpty ? "这个项目还没有可阅读的会话。":"从中栏选择会话，开始阅读。")
                    .font(face.caption).foregroundStyle(theme.faint)
            }.padding(.vertical,24).frame(maxWidth:.infinity,alignment:.leading)
        }
    }
}
