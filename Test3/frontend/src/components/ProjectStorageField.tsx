import { useEffect, useId, useRef, useState } from "react";
import { Alert, Button, Input, Modal, Select, Spin, Tooltip } from "antd";
import { ArrowUpOutlined, FolderOpenOutlined, FolderOutlined, ReloadOutlined } from "@ant-design/icons";
import { api } from "../api/client";
import type { ProjectStorage } from "../api/types";
import "./projectStorage.css";

export default function ProjectStorageField({
  value, onChange, disabled = false, onPickerOpenChange,
}: {
  value: string; onChange: (value: string) => void; disabled?: boolean;
  onPickerOpenChange?: (open: boolean) => void;
}) {
  const [open, setOpen] = useState(false);
  const fieldId = useId();
  const [listing, setListing] = useState<ProjectStorage | null>(null);
  const [address, setAddress] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [defaultError, setDefaultError] = useState("");
  const edited = useRef(Boolean(value));
  const defaultRoot = useRef("");
  const request = useRef<AbortController | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    api.projectStorage("", controller.signal).then((result) => {
      if (controller.signal.aborted) return;
      defaultRoot.current = result.default_root;
      if (!edited.current) onChange(result.default_root);
      if (!request.current) {
        setListing(result);
        setAddress(result.path);
      }
    }).catch((err) => {
      if (!controller.signal.aborted) setDefaultError(err.message || "保存位置读取失败");
    });
    return () => { controller.abort(); request.current?.abort(); };
  }, [onChange]);

  const browse = async (path: string) => {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setLoading(true);
    setError("");
    try {
      const result = await api.projectStorage(path, controller.signal);
      if (controller.signal.aborted) return;
      setListing(result);
      setAddress(result.path);
    } catch (err: any) {
      if (!controller.signal.aborted) setError(err.message || "无法读取文件夹");
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  };
  const close = () => {
    request.current?.abort();
    setLoading(false);
    setOpen(false);
    onPickerOpenChange?.(false);
  };
  return (
    <div className="project-storage-field">
      <label htmlFor={fieldId}>本地保存位置</label>
      <div className="project-storage-input">
        <Input
          id={fieldId}
          value={value}
          disabled={disabled}
          placeholder="绝对路径"
          onChange={(event) => {
            edited.current = true;
            setDefaultError("");
            onChange(event.target.value);
          }}
        />
        <Tooltip title="选择保存文件夹">
          <Button
            type="default" icon={<FolderOpenOutlined />} aria-label="选择保存文件夹"
            disabled={disabled}
            onClick={() => {
              setOpen(true);
              onPickerOpenChange?.(true);
              void browse(value.trim() === defaultRoot.current ? "" : value.trim());
            }}
          />
        </Tooltip>
      </div>
      {defaultError && <span role="alert">{defaultError}</span>}
      <Modal
        title="选择本地保存位置" open={open} onCancel={close}
        rootClassName="project-storage-modal" width={640}
        footer={[
          <Button key="cancel" onClick={close}>取消</Button>,
          <Button key="select" type="primary" disabled={loading || Boolean(error) || !listing?.selectable || address !== listing.path} onClick={() => {
            if (!listing) return;
            edited.current = true;
            onChange(listing.path);
            setDefaultError("");
            close();
          }}>选择此文件夹</Button>,
        ]}
      >
        <div className="project-storage-browser">
          <div className="project-storage-toolbar">
            <Tooltip title="上一级">
              <Button icon={<ArrowUpOutlined />} aria-label="上一级" disabled={loading || !listing?.parent} onClick={() => void browse(listing!.parent!)} />
            </Tooltip>
            <Select
              aria-label="磁盘与主目录" value={listing?.roots?.includes(address) ? address : undefined}
              placeholder="磁盘与主目录" disabled={loading} options={(listing?.roots || []).map((path) => ({ value: path, label: path }))}
              onChange={(path) => void browse(path)}
            />
            <Tooltip title="打开路径">
              <Button icon={<ReloadOutlined />} aria-label="打开路径" disabled={loading} onClick={() => void browse(address)} />
            </Tooltip>
          </div>
          <Input
            aria-label="浏览路径" value={address} disabled={loading}
            onChange={(event) => setAddress(event.target.value)}
            onPressEnter={(event) => { event.preventDefault(); void browse(address); }}
          />
          {error && <Alert type="error" message={error} showIcon />}
          {!error && listing?.reason && <Alert type="warning" message={listing.reason} showIcon />}
          <div className="project-storage-folders" aria-label="子文件夹" aria-busy={loading}>
            {loading ? <Spin /> : !error && (listing?.directories || []).map((directory) => (
              <button key={directory.path} type="button" onClick={() => void browse(directory.path)}>
                <FolderOutlined aria-hidden="true" /><span>{directory.name}</span>
              </button>
            ))}
            {!loading && !error && (listing?.directories || []).length === 0 && <p>没有子文件夹</p>}
          </div>
          {listing?.truncated && <span>仅显示前 500 个文件夹</span>}
        </div>
      </Modal>
    </div>
  );
}
