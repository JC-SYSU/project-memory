import Foundation

enum NativeReadResult { case complete([Message],retained:Bool),failed([Message],String),cancelled }
private final class NativeInbox {
    let stopped:()->Bool
    var failure="读取失败"
    var messages:[Message]=[]
    init(_ stopped:@escaping ()->Bool){self.stopped=stopped}
}
enum NativeRead{
    static func read(home:String,project:String,id:String,stopped:@escaping ()->Bool)->NativeReadResult{
        guard !project.utf8.contains(0),!id.utf8.contains(0) else{return .failed([],"invalid_argument")}
        let inbox=NativeInbox(stopped)
        let status=withExtendedLifetime(inbox){
            nt_read(home,project,id,Unmanaged.passUnretained(inbox).toOpaque(),{ptr in
                Unmanaged<NativeInbox>.fromOpaque(ptr!).takeUnretainedValue().stopped()
            },{ptr,rows,n in
                let box=Unmanaged<NativeInbox>.fromOpaque(ptr!).takeUnretainedValue()
                if box.stopped(){return false}
                for row in UnsafeBufferPointer(start:rows,count:n){
                    let text=String(decoding:UnsafeBufferPointer(start:row.title,count:row.len),as:UTF8.self)
                    box.messages.append(Message(id:box.messages.count,body:text,user:row.user,time:row.time))
                }
                return true
            },{ptr,s,n,keep in
                let box=Unmanaged<NativeInbox>.fromOpaque(ptr!).takeUnretainedValue()
                box.messages.removeLast(box.messages.count-keep)
                box.failure=String(decoding:UnsafeBufferPointer(start:s,count:n),as:UTF8.self)
            })
        }
        switch status{case 0,3:return .complete(inbox.messages,retained:status==3);case 2:return .cancelled;default:return .failed(inbox.messages,inbox.failure)}
    }
}
