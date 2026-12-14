import SwiftUI
import AppKit

@MainActor final class MemoryBook:ObservableObject {
    @Published var notes:[MemoryNote]=[]
    @Published var selected:String?
    @Published var evidence:[EvidenceLine]=[]
    @Published var detailStatus=""
    @Published var listStatus="请选择项目"
    @Published var showing=false
    private var project="", listing:Feed?, locating:Feed?
    func reset(){
        listing?.cancel();locating?.cancel();listing=nil;locating=nil;project="";selected=nil
        notes=[];evidence=[];showing=false;listStatus="请选择项目";detailStatus=""
    }
    func open(_ path:String){
        guard !path.isEmpty,path != project else{return}
        reset();project=path;listStatus="正在读取记忆…"
        let f=Feed();listing=f
        f.readNotes(path){[weak self] rows,failure in
            guard let self,self.listing === f else{return}
            self.notes=rows;self.listStatus=failure.map{"记忆库不可读："+$0} ?? (rows.isEmpty ? "此项目还没有记忆":"")
            if let first=rows.first{self.choose(first.id)}
        }
    }
    func choose(_ id:String){
        guard id != selected else{return}
        locating?.cancel();selected=id;evidence=[];showing=false;detailStatus="正在定位来源…"
        let f=Feed();locating=f
        f.readEvidence(project,id){[weak self] lines in
            guard let self,self.locating === f,self.selected==id else{return}
            self.evidence=lines;self.detailStatus=lines.isEmpty ? "没有可精确定位的来源发言":""
        }
    }
}
struct MemoryList:View {
    @Environment(\.readerTypeface) private var face
    @Environment(\.readerTheme) private var theme
    @ObservedObject var book:MemoryBook
    var body:some View {
        if book.notes.isEmpty{Text(book.listStatus).foregroundStyle(.secondary).frame(maxWidth:.infinity,maxHeight:.infinity)}
        else{
            PalaceRows(sections:[RowSection(id:nil,items:book.notes)],selected:book.selected,choose:book.choose){n in
                VStack(alignment:.leading,spacing:3){
                    Text(n.title).lineLimit(2)
                    Text((n.status=="archived" ? "已归档 · ":"")+n.date.formatted(date:.abbreviated,time:.omitted))
                        .font(face.caption).foregroundStyle(n.id==book.selected ? theme.paper.opacity(0.85):theme.faint)
                }.opacity(n.id==book.selected ? 1:0.8)
            }
        }
    }
}
struct MemoryDetail:View {
    @Environment(\.readerTypeface) private var face
    @Environment(\.readerTheme) private var theme
    @ObservedObject var book:MemoryBook
    let project:String,name:String
    let report:(String)->Void
    @State private var noteHeight:CGFloat?
    var body:some View {
        if let n=book.notes.first(where:{$0.id==book.selected}){
            VStack(alignment:.leading,spacing:12){
                Text("MEMORY NOTE").font(.caption.monospaced().weight(.semibold)).tracking(2).foregroundStyle(theme.accent)
                Text(n.title).font(.custom("Songti SC",size:28).weight(.semibold)).lineLimit(3)
                HStack(spacing:5){
                    CopyChip(title:name,value:project,kind:"项目路径",report:report)
                    Text("·");Text(n.date.formatted(date:.abbreviated,time:.shortened))
                }.font(face.caption).foregroundStyle(theme.faint)
                Divider()
                MarkdownPane(key:project+"|"+n.id,mode:"note",onHeight:{noteHeight=$0}){[MarkdownEntry(body:n.body)]}
                    .frame(maxHeight:noteHeight ?? .infinity).layoutPriority(1)
                if !book.evidence.isEmpty{Button("预览来源发言"){book.showing=true}.buttonStyle(PalaceAction(tone:.outline))}
                else {Text(book.detailStatus).font(face.caption).foregroundStyle(theme.faint)}
                Spacer(minLength:0)
            }.padding(.vertical,24)
            .sheet(isPresented:$book.showing){
                VStack(alignment:.leading,spacing:12){
                    Text("SOURCE PREVIEW").font(.caption2.monospaced().bold()).tracking(2).foregroundStyle(theme.accent)
                    Text("来源发言").font(face.headline);Text(n.title).foregroundStyle(theme.faint)
                    MarkdownPane(key:n.id,mode:"excerpt"){book.evidence.map{l in
                        MarkdownEntry(body:l.text,label:l.role+(l.source ? " · 来源原文":"")+"　L"+String(l.id),mine:l.role=="你",source:l.source)
                    }}
                    HStack{Spacer();Button("完成"){book.showing=false}.buttonStyle(PalaceAction(tone:.primary)).keyboardShortcut(.cancelAction)}
                }.padding(22).frame(width:500,height:420).foregroundStyle(theme.ink).presentationBackground(theme.paper)
            }
        }else{Text("选择一条记忆").foregroundStyle(.secondary).frame(maxWidth:.infinity,maxHeight:.infinity)}
    }
}
