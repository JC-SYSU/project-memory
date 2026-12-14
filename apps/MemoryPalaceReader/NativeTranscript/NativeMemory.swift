import Foundation

struct MemoryNote:Identifiable {
    let id:String,title:String,body:String,status:String,date:Date
}
struct EvidenceLine:Identifiable {
    let id:Int,role:String,text:String,source:Bool
}
private final class MemoryInbox {
    let feed:Feed, listing:Bool
    var notes:[MemoryNote]=[], evidence:[EvidenceLine]=[], failure:String?
    init(_ feed:Feed,_ listing:Bool){self.feed=feed;self.listing=listing}
}
extension Feed{
    func readNotes(_ project:String,receive:@escaping @MainActor ([MemoryNote],String?)->Void){
        readMemory(project:project,record:nil){receive($0.notes,$0.failure)}
    }
    func readEvidence(_ project:String,_ record:String,receive:@escaping @MainActor ([EvidenceLine])->Void){
        readMemory(project:project,record:record){receive($0.evidence)}
    }
    private func readMemory(project:String,record:String?,receive:@escaping @MainActor (MemoryInbox)->Void){
        Engine.reads.async{[self] in
            guard !cancelled else{return}
            let box=MemoryInbox(self,record==nil)
            func run(_ id:UnsafePointer<UInt8>?,_ len:Int){
                nt_memory(project,id,len,Unmanaged.passUnretained(box).toOpaque(),{ptr in
                    Unmanaged<MemoryInbox>.fromOpaque(ptr!).takeUnretainedValue().feed.cancelled
                },{ptr,p in
                    let box=Unmanaged<MemoryInbox>.fromOpaque(ptr!).takeUnretainedValue()
                    guard !box.feed.cancelled,let r=p?.pointee else{return false}
                    func text(_ t:ScanText)->String{String(decoding:UnsafeBufferPointer(start:t.p,count:t.n),as:UTF8.self)}
                    if box.listing{
                        box.notes.append(MemoryNote(id:text(r.id),title:text(r.title),body:text(r.body),status:text(r.status),date:Date(timeIntervalSince1970:r.time)))
                    }else{
                        box.evidence.append(EvidenceLine(id:Int(r.line),role:r.user ? "你":"助手",text:text(r.body),source:r.source))
                    }
                    return true
                },{ptr,s,n in
                    Unmanaged<MemoryInbox>.fromOpaque(ptr!).takeUnretainedValue().failure=String(decoding:UnsafeBufferPointer(start:s,count:n),as:UTF8.self)
                })
            }
            if let id=record{id.utf8CString.withUnsafeBytes{run($0.bindMemory(to:UInt8.self).baseAddress,$0.count-1)}}else{run(nil,0)}
            DispatchQueue.main.async{if !self.cancelled{receive(box)}}
        }
    }
}
