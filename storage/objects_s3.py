# S3 对象存储（惰性 boto3）。key 前缀 tenant/<tenant>/reports/。
from storage.interfaces import StorageUnavailable


class S3ObjectStore:
    def __init__(self, bucket: str, prefix: str = ""):
        if not bucket:
            raise StorageUnavailable("缺少 OBJECT_STORE_BUCKET")
        try:
            import boto3  # noqa: F401
        except ImportError as e:
            raise StorageUnavailable("未安装 boto3，请 pip install boto3") from e
        import boto3
        self.bucket = bucket
        self.prefix = prefix.strip("/")
        self._s3 = boto3.client("s3")

    def _full(self, key: str) -> str:
        return f"{self.prefix}/{key}" if self.prefix else key

    def put(self, key: str, data: bytes | str, content_type: str = "text/plain") -> str:
        body = data.encode("utf-8") if isinstance(data, str) else data
        self._s3.put_object(Bucket=self.bucket, Key=self._full(key), Body=body,
                            ContentType=content_type)
        return self.uri(key)

    def get(self, key: str) -> bytes | None:
        try:
            r = self._s3.get_object(Bucket=self.bucket, Key=self._full(key))
            return r["Body"].read()
        except Exception:
            return None

    def exists(self, key: str) -> bool:
        try:
            self._s3.head_object(Bucket=self.bucket, Key=self._full(key))
            return True
        except Exception:
            return False

    def delete(self, key: str) -> bool:
        try:
            self._s3.delete_object(Bucket=self.bucket, Key=self._full(key))
            return True
        except Exception:
            return False

    def iter_prefix(self, prefix: str = "") -> list[str]:
        out = []
        token = None
        while True:
            kw = {"Bucket": self.bucket, "Prefix": self._full(prefix)}
            if token:
                kw["ContinuationToken"] = token
            r = self._s3.list_objects_v2(**kw)
            for o in r.get("Contents", []):
                out.append(o["Key"])
            if not r.get("IsTruncated"):
                break
            token = r.get("NextContinuationToken")
        return out

    def uri(self, key: str) -> str:
        return f"s3://{self.bucket}/{self._full(key)}"
