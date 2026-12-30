import Foundation

// String keys use Swift's canonical equality, including for imported non-UUID IDs.
private func withIndexKey<T>(_ key:String,_ body:(UnsafePointer<UInt8>?,Int)->T)->T{
    var value=key.utf8.allSatisfy{$0<128} ? key:key.precomposedStringWithCanonicalMapping
    return value.withUTF8{body($0.baseAddress,$0.count)}
}

@MainActor final class SessionIndex{
    private let handle=si_new()!
    private var slots:[Session]=[]
    private var cached:[Session]?
    deinit{si_free(handle)}
    func put(_ row:Session){
        let slot=withIndexKey(row.id){si_put(handle,$0,$1,row.time,row.client=="codex")}
        if slot==slots.count{slots.append(row)}else{slots[slot]=row}
        cached=nil
    }
    func row(_ id:String)->Session?{
        let slot=withIndexKey(id){si_find(handle,$0,$1)}
        return slot<0 ? nil:slots[slot]
    }
    var sources:String{
        let c=si_codex(handle), other=slots.count-c
        return [other>0 ? "Claude Code · \(other)":nil,c>0 ? "Codex · \(c)":nil].compactMap{$0}.joined(separator:"　/　")
    }
    func leave(_ visible:[Session]){cached=visible}
    func enter()->[Session]{
        if let cached{self.cached=nil;return cached}
        var result:[Session]=[];publish(into:&result);return result
    }
    private struct Output{
        let slots:[Session]
        var result:[Session]
    }
    func publish(into visible:inout [Session]){
        let prefix=si_prefix(handle)
        var output=Output(slots:slots,result:[])
        if prefix==visible.count{swap(&output.result,&visible)}
        let skip=output.result.count
        output.result.reserveCapacity(slots.count)
        withUnsafeMutablePointer(to:&output){ptr in
            si_order(handle,skip,ptr,{ctx,indices,n in
                let dest=ctx!.assumingMemoryBound(to:Output.self)
                for slot in UnsafeBufferPointer(start:indices,count:n){
                    dest.pointee.result.append(dest.pointee.slots[slot])
                }
            })
        }
        visible=output.result
    }
}
